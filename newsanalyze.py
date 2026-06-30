import os
import sys
import json
import time
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

TWITTER_USERNAME = os.getenv("TWITTER_USERNAME")
TWITTER_EMAIL = os.getenv("TWITTER_EMAIL")
TWITTER_PASSWORD = os.getenv("TWITTER_PASSWORD")
TWIKIT_COOKIES_FILE = os.getenv("TWIKIT_COOKIES_FILE", "twikit_cookies.json")

# twitterapi.io: Paid but highly economical (~$0.15/1000 tweets), reliable
# third-party X/Twitter API. Used as the primary X source while twikit is broken
# (since March 2026). It is an independent service with no official connection to X Corp:
# https://twitterapi.io
TWITTERAPI_IO_KEY = os.getenv("TWITTERAPI_IO_KEY")
TWITTERAPI_IO_BASE = "https://api.twitterapi.io"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
LLM_MODEL = os.getenv("LLM_MODEL", "gemini-2.5-flash")

if TWITTERAPI_IO_KEY:
    logger.info("[X] twitterapi.io API key found, the X side will use this as primary.")
elif not (TWITTER_USERNAME and TWITTER_EMAIL and TWITTER_PASSWORD):
    logger.warning(
        "X login credentials for twikit are missing (.env) and TWITTERAPI_IO_KEY is "
        "not defined. The X side will only work with the ntscraper/Nitter fallback "
        "(unstable). The RSS source is not affected by this."
    )
if not GEMINI_API_KEY:
    logger.warning("GEMINI_API_KEY not found. Please check your .env file.")

DEFAULT_KEYWORDS = ["transfer", "here we go", "sign", "signing", "deal", "medical", "agreement"]

# RSS Sources: (source_name, feed_url)
# NOTE: RSS URLs are occasionally changed/closed by publishers.
# After adding/updating a new source, run `python test_rss_feeds.py`
# to verify it is actually accessible.
RSS_FEEDS = [
    ("BBC Sport Football", "https://feeds.bbci.co.uk/sport/football/rss.xml"),
    ("Sky Sports", "https://www.skysports.com/rss/12040"),
    ("Mirror Sport", "https://www.mirror.co.uk/sport/football/?service=rss"),
    ("The Guardian Football", "https://www.theguardian.com/football/rss"),
    ("90min", "https://www.90min.com/posts.rss"),
    ("Daily Mail Football", "https://www.dailymail.co.uk/sport/football/index.rss"),
    ("CaughtOffside", "https://caughtoffside.com/feed/"),
    ("101GreatGoals", "https://www.101greatgoals.com/feed/"),
]

# Reliability Tiers: Provided as a reference to the LLM during source evaluation.
RELIABILITY_TIERS = {
    "tier_1": {
        "score_range": "90-100%",
        "examples": [
            "Fabrizio Romano", "David Ornstein", "Gianluca Di Marzio",
            "BBC Sport", "Sky Sports", "The Guardian",
        ],
        "desc": "Internationally recognized journalists/institutions with a very strong verification history.",
    },
    "tier_2": {
        "score_range": "70-89%",
        "examples": [
            "Mirror Sport", "90min", "Daily Mail", "101GreatGoals",
            "Club/league-specific beat reporters",
        ],
        "desc": "Media specialized in a specific club/league or medium-sized outlets; generally reliable but can occasionally report early or incorrect information.",
    },
    "tier_3": {
        "score_range": "40-69%",
        "examples": ["CaughtOffside", "General sports news accounts, fan pages"],
        "desc": "Unverified accounts relaying second-hand news. Gossip-oriented sites like CaughtOffside are more prone to speculation.",
    },
    "tier_5": {
        "score_range": "0-39%",
        "examples": ["Anonymous accounts, 'parody' accounts, unverified troll/joke accounts"],
        "desc": "Source unclear, mostly speculation or misinformation.",
    },
}


@dataclass
class NewsItem:
    """A data structure that holds X tweets and RSS news in a common format."""
    source_type: str       # "twitter" | "rss"
    source_name: str       # like "@username" or "BBC Sport Football"
    text: str
    published_at: datetime
# ---------------------------------------------------------------------------
# 1) X / TWITTER SCRAPING (twitterapi.io -> twikit -> ntscraper fallback)
# ---------------------------------------------------------------------------
from typing import List
def _matches_keywords(text: str, keywords: list[str]) -> bool:
    lowered = text.lower()
    return any(kw.lower() in lowered for kw in keywords)


def _get_tweets_twitterapi_io(
        player_name: str, limit: int, keywords: list[str], start_time: datetime
) -> List[NewsItem]:
    """
    Primary method: twitterapi.io (paid, low-cost third-party API).
    Does not require login, only an API key. Most stable option since twikit breakage.
    Documentation: https://docs.twitterapi.io

    Includes exponential backoff handling for 429 (Too Many Requests) errors
    to prevent premature fallback to twikit/ntscraper on transient rate limits.
    """
    import requests

    if not TWITTERAPI_IO_KEY:
        raise EnvironmentError("TWITTERAPI_IO_KEY is not defined.")

    keyword_clause = " OR ".join(f'"{kw}"' for kw in keywords)
    since_unix = int(start_time.timestamp())
    query = f'"{player_name}" ({keyword_clause}) -filter:replies lang:en since_time:{since_unix}'

    headers = {"X-API-Key": TWITTERAPI_IO_KEY}
    results: List[NewsItem] = []
    cursor = None

    max_retries = 4  # Maximum retries per 429 error
    base_delay = 3  # Seconds, doubles each attempt (3, 6, 12, 24)

    while len(results) < limit:
        params = {"query": query, "queryType": "Latest"}
        if cursor:
            params["cursor"] = cursor

        resp = None
        for attempt in range(max_retries):
            resp = requests.get(
                f"{TWITTERAPI_IO_BASE}/twitter/tweet/advanced_search",
                headers=headers,
                params=params,
                timeout=20,
            )
            if resp.status_code != 429:
                break

            wait = base_delay * (2 ** attempt)
            logger.warning(
                f"[twitterapi.io] Received 429 (Attempt {attempt + 1}/{max_retries}), "
                f"retrying in {wait}s..."
            )
            time.sleep(wait)
        else:
            logger.error(f"[twitterapi.io] Still receiving 429 after {max_retries} attempts.")

        resp.raise_for_status()
        data = resp.json()

        tweets = data.get("tweets", [])
        if not tweets:
            break

        for t in tweets:
            text = t.get("text", "")
            if not _matches_keywords(text, keywords):
                continue

            try:
                # Format: "Sun Feb 08 12:00:00 +0000 2026"
                created_at = datetime.strptime(
                    t.get("createdAt", ""), "%a %b %d %H:%M:%S %z %Y"
                )
            except (ValueError, TypeError):
                created_at = datetime.now(timezone.utc)

            if created_at < start_time:
                continue

            author = t.get("author", {}) or {}
            results.append(
                NewsItem(
                    source_type="twitter",
                    source_name=f"@{author.get('userName', 'unknown')}",
                    text=text,
                    published_at=created_at,
                    url=t.get("url", "") or f"https://x.com/i/status/{t.get('id', '')}",
                    engagement=(t.get("likeCount", 0) or 0) + (t.get("retweetCount", 0) or 0),
                )
            )
            if len(results) >= limit:
                break

        cursor = data.get("next_cursor")
        if not cursor or not data.get("has_next_page", False):
            break

        # Slower pagination reduces potential rate limit thresholds
        time.sleep(1)

    return results


async def _get_tweets_twikit(
        player_name: str, limit: int, keywords: List[str], start_time: datetime
) -> list[NewsItem]:
    from twikit import Client as TwikitClient

    if not (TWITTER_USERNAME and TWITTER_EMAIL and TWITTER_PASSWORD):
        raise EnvironmentError("Missing X credentials for twikit (.env).")

    client = TwikitClient(language="en-US")

    if os.path.exists(TWIKIT_COOKIES_FILE):
        client.load_cookies(TWIKIT_COOKIES_FILE)
    else:
        await client.login(
            auth_info_1=TWITTER_USERNAME,
            auth_info_2=TWITTER_EMAIL,
            password=TWITTER_PASSWORD,
        )
        client.save_cookies(TWIKIT_COOKIES_FILE)

    keyword_clause = " OR ".join(f'"{kw}"' for kw in keywords)
    query = f'"{player_name}" ({keyword_clause}) -filter:retweets lang:en'

    tweets = await client.search_tweet(query, product="Latest", count=min(limit, 40))

    results: List[NewsItem] = []
    for t in tweets:
        created_at = t.created_at_datetime
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        if created_at < start_time:
            continue
        if not _matches_keywords(t.text, keywords):
            continue

        results.append(
            NewsItem(
                source_type="twitter",
                source_name=f"@{t.user.screen_name}",
                text=t.text,
                published_at=created_at,
                url=f"https://x.com/{t.user.screen_name}/status/{t.id}",
                engagement=(t.favorite_count or 0) + (t.retweet_count or 0),
            )
        )
        if len(results) >= limit:
            break

    return results


def _get_tweets_ntscraper(
        player_name: str, limit: int, keywords: List[str], start_time: datetime
) -> List[NewsItem]:
    from ntscraper import Nitter

    scraper = Nitter(log_level=1, skip_instance_check=False)
    keyword_clause = " OR ".join(keywords)
    search_term = f"{player_name} ({keyword_clause})"

    raw = scraper.get_tweets(search_term, mode="term", number=limit)
    tweets_raw = raw.get("tweets", []) if raw else []

    results: List[NewsItem] = []
    for t in tweets_raw:
        text = t.get("text", "")
        if not _matches_keywords(text, keywords):
            continue

        date_str = t.get("date")
        try:
            created_at = datetime.strptime(date_str, "%b %d, %Y · %I:%M %p UTC").replace(
                tzinfo=timezone.utc
            )
        except (ValueError, TypeError):
            created_at = datetime.now(timezone.utc)

        if created_at < start_time:
            continue

        author = t.get("user", {}) or {}
        stats = t.get("stats", {}) or {}

        results.append(
            NewsItem(
                source_type="twitter",
                source_name=f"@{author.get('username', 'unknown')}",
                text=text,
                published_at=created_at,
                url=t.get("link", ""),
                engagement=(stats.get("likes", 0) or 0) + (stats.get("retweets", 0) or 0),
            )
        )
        if len(results) >= limit:
            break

    return results


def get_tweets(
        player_name: str,
        limit: int = 20,
        keywords: Optional[List[str]] = None,
        hours_back: int = 48,
) -> List[NewsItem]:
    """
    Executes the X/Twitter fallback pipeline:
      1) twitterapi.io (Paid but reliable, evaluated if TWITTERAPI_IO_KEY exists)
      2) twikit (Free, requires authentication, server-side breakage reported)
      3) ntscraper/Nitter (Free, anonymous, volatile structure)
    Returns an empty list if all backends fail. RSS runs independently.
    """
    keywords = keywords or DEFAULT_KEYWORDS
    start_time = datetime.now(timezone.utc) - timedelta(hours=hours_back)

    if TWITTERAPI_IO_KEY:
        try:
            logger.info(f"[twitterapi.io] Searching tweets for '{player_name}'...")
            results = _get_tweets_twitterapi_io(player_name, limit, keywords, start_time)
            if results:
                logger.info(f"[twitterapi.io] Found {len(results)} tweets.")
                return results
            logger.warning("[twitterapi.io] Empty result set returned. Triggering twikit fallback.")
        except Exception as e:
            logger.warning(f"[twitterapi.io] Request failed ({e}). Falling back to twikit.")

    try:
        logger.info(f"[twikit] Searching tweets for '{player_name}'...")
        results = asyncio.run(_get_tweets_twikit(player_name, limit, keywords, start_time))
        if results:
            logger.info(f"[twikit] Found {len(results)} tweets.")
            return results
        logger.warning("[twikit] Empty result set returned. Triggering ntscraper fallback.")
    except Exception as e:
        logger.warning(f"[twikit] Request failed ({e}). Falling back to ntscraper.")

    try:
        logger.info(f"[ntscraper] Searching tweets for '{player_name}'...")
        results = _get_tweets_ntscraper(player_name, limit, keywords, start_time)
        logger.info(f"[ntscraper] Found {len(results)} tweets.")
        return results
    except Exception as e:
        logger.error(f"[ntscraper] Execution failed ({e}). X pipeline exhausted. Continuing to RSS.")
        return []


# ---------------------------------------------------------------------------
# 2) RSS FEED PARSING
# ---------------------------------------------------------------------------

def get_rss_news(
        player_name: str,
        limit: int = 20,
        hours_back: int = 336,
) -> List[NewsItem]:
    """
    Scans configured RSS networks to extract articles mentioning the target player
    in the title or content body within the requested timestamp window.
    """
    import feedparser

    # Some publishers drop connections missing a reliable browser header
    feedparser.USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 transfer-news-analyzer/1.0"
    )

    start_time = datetime.now(timezone.utc) - timedelta(hours=hours_back)
    name_lower = player_name.lower()
    name_parts = [p for p in name_lower.split() if len(p) > 2]

    results: List[NewsItem] = []

    for source_name, feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            status = getattr(feed, "status", None)
            if status and status >= 400:
                logger.warning(f"[RSS] '{source_name}' returned HTTP status {status}. Skipping.")
                continue
            if getattr(feed, "bozo", False) and not getattr(feed, "entries", None):
                logger.warning(
                    f"[RSS] Unable to parse '{source_name}' ({getattr(feed, 'bozo_exception', 'unknown error')}).")
                continue

            for entry in feed.entries:
                title = entry.get("title", "") or ""
                summary = entry.get("summary", "") or entry.get("description", "") or ""
                combined = f"{title} {summary}"
                combined_lower = combined.lower()

                # Rule match: Complete term or all long substrings must exist
                if name_lower not in combined_lower:
                    if not name_parts or not all(p in combined_lower for p in name_parts):
                        continue

                published_at = None
                for date_field in ("published_parsed", "updated_parsed"):
                    parsed = entry.get(date_field)
                    if parsed:
                        published_at = datetime(*parsed[:6], tzinfo=timezone.utc)
                        break
                if published_at is None:
                    published_at = datetime.now(timezone.utc)

                if published_at < start_time:
                    continue

                results.append(
                    NewsItem(
                        source_type="rss",
                        source_name=source_name,
                        text=f"{title.strip()} — {summary.strip()}"[:600],
                        published_at=published_at,
                        url=entry.get("link", ""),
                        engagement=0,
                    )
                )
        except Exception as e:
            logger.warning(f"[RSS] Error processing '{source_name}': {e}")
            continue

    results.sort(key=lambda item: item.published_at, reverse=True)
    if limit:
        results = results[:limit]

    logger.info(f"[RSS] Found {len(results)} articles for '{player_name}'.")
    return results


# ---------------------------------------------------------------------------
# 3) TRANSFERMARKT INTEGRATION
# ---------------------------------------------------------------------------

@dataclass
class TransfermarktInfo:
    """Structured valuation and structural player card data from Transfermarkt."""
    found: bool = False
    player_name: str = ""
    current_club: str = ""
    market_value: str = ""
    contract_expires: str = ""
    age: str = ""
    position: str = ""
    profile_url: str = ""
    error: str = ""


TRANSFERMARKT_BASE = "https://www.transfermarkt.com"
TRANSFERMARKT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def _tm_search_player_url(player_name: str) -> Optional[str]:
    """Queries Transfermarkt engine and retrieves the top player matching path profile."""
    import requests
    from bs4 import BeautifulSoup
    from urllib.parse import quote

    search_url = (
        f"{TRANSFERMARKT_BASE}/schnellsuche/ergebnis/schnellsuche"
        f"?query={quote(player_name)}"
    )

    resp = requests.get(search_url, headers=TRANSFERMARKT_HEADERS, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    result_table = soup.select_one("table.items")
    if not result_table:
        return None

    first_link = result_table.select_one("td.hauptlink a[href*='/profil/spieler/']")
    if not first_link or not first_link.get("href"):
        return None

    href = first_link["href"]
    if href.startswith("/"):
        href = TRANSFERMARKT_BASE + href
    return href


def get_transfermarkt_info(player_name: str) -> TransfermarktInfo:
    """
    Extracts essential player card metadata directly from the source layout.
    Failures drop gracefully into the object error attribute without blocking pipelines.
    """
    import requests
    from bs4 import BeautifulSoup

    try:
        profile_url = _tm_search_player_url(player_name)
        if not profile_url:
            return TransfermarktInfo(
                found=False,
                error=f"No results located for '{player_name}' on Transfermarkt.",
            )

        resp = requests.get(profile_url, headers=TRANSFERMARKT_HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        info = TransfermarktInfo(found=True, profile_url=profile_url)

        name_tag = soup.select_one("h1.data-header__headline-wrapper")
        if name_tag:
            info.player_name = " ".join(name_tag.get_text(strip=True).split())

        club_tag = soup.select_one("span.data-header__club a")
        if club_tag:
            info.current_club = club_tag.get_text(strip=True)

        market_value_tag = soup.select_one("a.data-header__market-value-wrapper")
        if market_value_tag:
            info.market_value = market_value_tag.get_text(strip=True).split("Last")[0].strip()

        detail_items = soup.select("span.data-header__label")
        for label in detail_items:
            label_text = label.get_text(strip=True).lower()
            value_tag = label.find_next_sibling("span", class_="data-header__content")
            value_text = value_tag.get_text(strip=True) if value_tag else ""

            if "contract" in label_text:
                info.contract_expires = value_text
            elif "age" in label_text:
                info.age = value_text
            elif "position" in label_text:
                info.position = value_text

        return info

    except requests.exceptions.RequestException as e:
        return TransfermarktInfo(found=False, error=f"Network anomaly: {e}")
    except Exception as e:
        return TransfermarktInfo(found=False, error=f"Unexpected parsing error: {e}")


# ---------------------------------------------------------------------------
# 4) LOCAL ARCHIVE ENGINE
# ---------------------------------------------------------------------------

ARCHIVE_FILE = os.getenv("NEWS_ARCHIVE_FILE", "news_archive.json")


def _archive_key(player_name: str, item: NewsItem) -> str:
    unique = item.url or item.text[:120]
    return f"{player_name.lower()}|{item.source_type}|{item.source_name}|{unique}"


def _load_archive() -> dict:
    if not os.path.exists(ARCHIVE_FILE):
        return {}
    try:
        with open(ARCHIVE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"[Archive] Failed to parse '{ARCHIVE_FILE}' ({e}). Utilizing empty state.")
        return {}


def _save_archive(archive: dict) -> None:
    try:
        with open(ARCHIVE_FILE, "w", encoding="utf-8") as f:
            json.dump(archive, f, ensure_ascii=False, indent=2)
    except OSError as e:
        logger.warning(f"[Archive] Could not write store updates to disk: {e}")


def _archive_news(player_name: str, items: List[NewsItem]) -> None:
    archive = _load_archive()
    added = 0
    for item in items:
        key = _archive_key(player_name, item)
        if key not in archive:
            archive[key] = {
                "source_type": item.source_type,
                "source_name": item.source_name,
                "text": item.text,
                "published_at": item.published_at.isoformat(),
                "url": item.url,
                "engagement": item.engagement,
                "player_name": player_name,
            }
            added += 1
    if added:
        _save_archive(archive)
        logger.info(f"[Archive] Indexed {added} fresh records (Total inventory: {len(archive)}).")


def _get_archived_news(player_name: str, hours_back: int) -> List[NewsItem]:
    archive = _load_archive()
    start_time = datetime.now(timezone.utc) - timedelta(hours=hours_back)
    name_lower = player_name.lower()

    results: List[NewsItem] = []
    for entry in archive.values():
        if entry.get("player_name", "").lower() != name_lower:
            continue
        try:
            published_at = datetime.fromisoformat(entry["published_at"])
        except (KeyError, ValueError):
            continue
        if published_at < start_time:
            continue

        results.append(
            NewsItem(
                source_type=entry.get("source_type", "rss"),
                source_name=entry.get("source_name", "Archive"),
                text=entry.get("text", ""),
                published_at=published_at,
                url=entry.get("url", ""),
                engagement=entry.get("engagement", 0),
            )
        )

    return results


def get_all_news(
        player_name: str,
        limit: int = 20,
        hours_back: int = 336,
) -> List[NewsItem]:
    """Combines active scrape cycles with existing history indices to compile a deduplicated collection."""
    tweets = get_tweets(player_name, limit=limit, hours_back=hours_back)
    rss_news = get_rss_news(player_name, limit=limit, hours_back=hours_back)

    live = tweets + rss_news
    _archive_news(player_name, live)

    archived = _get_archived_news(player_name, hours_back=hours_back)

    seen = set()
    combined: List[NewsItem] = []
    for item in live + archived:
        dedup_key = item.url or item.text[:120]
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        combined.append(item)

    combined.sort(key=lambda item: item.published_at, reverse=True)
    if limit:
        combined = combined[: max(limit, len(live))]

    if not combined:
        logger.warning(
            f"No contextual items found for '{player_name}' across active scrapers or local disk database."
        )
    else:
        logger.info(
            f"'{player_name}' compiled dataset: {len(combined)} records "
            f"(Live discovered: {len(live)}, Historical warehouse: {len(archived)})."
        )

    return combined


# ---------------------------------------------------------------------------
# 5) INTELLIGENT COGNITION ENGINE (Gemini, Structured JSON Out)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = f"""You are an expert football transfer intelligence analyst. You will be provided with raw social media tweets and RSS news feeds concerning a professional player. Your directive is to evaluate this information and generate a precise, summarized transfer status report.

SOURCE RELIABILITY TIERS (Reference guidelines for validation scoring):
{json.dumps(RELIABILITY_TIERS, ensure_ascii=False, indent=2)}

EVALUATION RULES:
1. Examine the exact publisher handle or identity and tone context (official stance vs pure speculation) for every item.
2. Filter RSS channels (BBC, Sky Sports, etc.) as highly verified relative to baseline X accounts. Renowned tier-1 reporters (Romano, Ornstein) should be weighted optimally.
3. Boost validation metrics proportionally if multi-angle cross-referencing yields identical trends.
4. Call out explicit contradictions or rumors within the "guncel_durum" and "kaynak_degerlendirmesi" fields rather than choosing arbitrarily.
5. Avoid confirming unverified data patterns as structural facts. Keep projections pragmatic.
6. If the payload arrives empty, clearly output zero values alongside appropriate explanations.

OUTPUT SCHEMA - STRICTLY VALID UNADORNED JSON ONLY. DO NOT INCLUDE MARKDOWN BLOCKS OR DISCOVERY VERBIAGE:
{{
 
  "player_name": "string",
  "current_club": "string",
  "interested_clubs": "string",
  "current_status": "string",
  "score": "integer (0-100)",
  "source_evaluation": "string"

}}
"""


def analyze_transfer_news(
        player_name: str,
        news_list: List[NewsItem],
        tm_info: Optional["TransfermarktInfo"] = None,
) -> dict:
    """Dispatches aggregated text arrays to Gemini and receives a clean structured JSON schema payload."""
    from google import genai
    from google.genai import types

    if not GEMINI_API_KEY:
        raise EnvironmentError("GEMINI_API_KEY environment variable is not defined.")

    if not news_list and not (tm_info and tm_info.found):
        return {
                "player_name": player_name,
                "current_club": "Unknown",
                "interested_clubs": "Unknown",
                "current_status": "No contextual data discovered for this asset across available tracking metrics.",
                "score": 0,
                "source_evaluation": "Source parameters empty.",
        }

    news_block = "\n\n".join(
        f"[Type: {item.source_type} | Publisher: {item.source_name} | "
        f"Engagements: {item.engagement} | Time: {item.published_at.isoformat()} | Link: {item.url}]\n"
        f"{item.text}"
        for item in news_list
    )

    tm_block = ""
    if tm_info and tm_info.found:
        tm_block = (
            "\n\n[TRANSFERMARKT - OFFICIAL PLAYER STATS CARD]\n"
            f"Asset Identity: {tm_info.player_name or player_name}\n"
            f"Current Registry: {tm_info.current_club or 'Unknown'}\n"
            f"Market Valuation: {tm_info.market_value or 'Unknown'}\n"
            f"Contract Expiry: {tm_info.contract_expires or 'Unknown'}\n"
            f"Age: {tm_info.age or 'Unknown'}\n"
            f"Position: {tm_info.position or 'Unknown'}\n"
            f"URL Reference: {tm_info.profile_url}\n"
            "CRITICAL NOTE: Treat this registry block as the single source of truth for the 'mevcut_kulup' parameter. "
            "If breaking streams suggest a transaction has concluded, state this contrast in 'guncel_durum' but maintain "
            "this registered entity default."
        )
    elif tm_info and not tm_info.found:
        tm_block = f"\n\n[TRANSFERMARKT] Query exception: {tm_info.error}\n"

    user_prompt = (
        f"Target Player: {player_name}\n\n"
        f"Below are {len(news_list)} gathered records to parse. "
        f"Evaluate the data streams and yield a clean JSON template:\n\n{news_block}{tm_block}"
    )

    client = genai.Client(api_key=GEMINI_API_KEY)

    try:
        response = client.models.generate_content(
            model=LLM_MODEL,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.2,
                response_mime_type="application/json",
            ),
        )
        return json.loads(response.text)

    except Exception as e:
        logger.error(f"LLM Cognitive analysis failure: {e}")
        raise


# ---------------------------------------------------------------------------
# 6) END-TO-END EXECUTION PIPELINE
# ---------------------------------------------------------------------------

def run_transfer_report(player_name: str, limit: int = 20, hours_back: int = 336) -> dict:
    """Combines extraction layers and optimization logic to assemble a definitive player profile."""
    logger.info(
        f"Initiating multi-channel search for '{player_name}' (Timeline scope: last {hours_back} hours)..."
    )
    news = get_all_news(player_name, limit=limit, hours_back=hours_back)

    logger.info(f"Fetching structural identity indexes from Transfermarkt for '{player_name}'...")
    tm_info = get_transfermarkt_info(player_name)
    if tm_info.found:
        logger.info(
            f"[Transfermarkt] Successfully resolved context for '{player_name}' -> "
            f"Club Registry: {tm_info.current_club or 'Unknown'}"
        )
    else:
        logger.warning(f"[Transfermarkt] Data resolution skipped for '{player_name}': {tm_info.error}")

    report = analyze_transfer_news(player_name, news, tm_info=tm_info)

    # Fallback override safety mechanism
    if tm_info.found and tm_info.current_club:
        if not report.get("mevcut_kulup") or report.get("mevcut_kulup") in ("Unknown", "Bilinmiyor", ""):
            report["mevcut_kulup"] = tm_info.current_club

    return report


def _format_report_markdown(report: dict) -> str:
    return (
                f"### {report.get('player_name', '')}\n"
                f"- **Current Club:** {report.get('current_club', '')}\n"
                f"- **Interested Clubs:** {report.get('interested_clubs', '')}\n"
                f"- **Transfer Status:** {report.get('current_status', '')}\n"
                f"- **Confidence Score:** `%{report.get('score', 0)}` (Accuracy Metric)\n"
                f"- **Source Verification Assessment:** {report.get('source_evaluation', '')}\n"
    )


# ---------------------------------------------------------------------------
# 7) BATCH TRACKING & PROFESSIONAL EXCEL ENGINE
# ---------------------------------------------------------------------------

def run_batch_reports(
        player_names: List[str], limit: int = 20, delay_seconds: int = 2, hours_back: int = 336
) -> List[dict]:
    """Runs a sequence of queries across multiple entities. Tolerates local errors safely with fallback tags."""
    reports: List[dict] = []
    total = len(player_names)

    for i, name in enumerate(player_names, start=1):
        name = name.strip()
        if not name:
            continue

        logger.info(f"[{i}/{total}] Processing target entity: '{name}'...")
        try:
            report = run_transfer_report(name, limit=limit, hours_back=hours_back)
        except Exception as e:
            logger.error(f"[{i}/{total}] Exception raised for entity '{name}': {e}")
            report = {
                        "player_name": name,
                        "current_club": "ERROR",
                        "interested_clubs": "ERROR",
                        "current_status": f"Pipeline failure exception: {e}",
                        "score": 0,
                        "source_evaluation": "ERROR",
            }

        reports.append(report)

        if i < total:
            time.sleep(delay_seconds)

    return reports


def export_to_excel(reports: List[dict], output_path: str) -> None:
    """Maps array summaries onto a cleanly formatted corporate spreadsheet layout."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Transfer Report Analysis"

    headers = [
        "Player Name", "Current Club", "Interested Clubs",
        "Transfer Status Summary", "Confidence Score (%)", "Source Evaluation",
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.freeze_panes = "A2"

    green_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    yellow_fill = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
    red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

    for report in reports:
        row = [    
                report.get("player_name", ""),
                report.get("current_club", ""),
                report.get("interested_clubs", ""),
                report.get("current_status", ""),
                report.get("score", 0),
                report.get("source_evaluation", ""),
        ]
        ws.append(row)

        row_idx = ws.max_row
        score_cell = ws.cell(row=row_idx, column=5)
        try:
            score = int(report.get("skor", 0))
        except (TypeError, ValueError):
            score = 0

        if score >= 70:
            score_cell.fill = green_fill
        elif score >= 40:
            score_cell.fill = yellow_fill
        else:
            score_cell.fill = red_fill

        for col_idx in range(1, len(headers) + 1):
            ws.cell(row=row_idx, column=col_idx).alignment = Alignment(
                vertical="top", wrap_text=True
            )

    col_widths = [20, 22, 28, 45, 10, 45]
    for i, width in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width

    wb.save(output_path)
    logger.info(f"Professional Excel artifact generated successfully: {output_path}")


def _read_player_list(arg: str) -> List[str]:
    if arg.lower().endswith(".txt") and os.path.exists(arg):
        with open(arg, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]
    return [p.strip() for p in arg.split(",") if p.strip()]


# ---------------------------------------------------------------------------
# 8) COMMAND LINE TERMINAL ENTRY POINT
# ---------------------------------------------------------------------------

def _print_usage():
    print(
        "Usage Syntax Guide:\n"
        "  Single Entity Assessment Mode (Standard Markdown CLI stream):\n"
        "    python transfer_news_analyzer.py \"Player Name\" [limit] [days_back]\n\n"
        "  Batch Automated Excel Run (Explicit Comma-Separated String input):\n"
        "    python transfer_news_analyzer.py --excel \"Player A,Player B\" [limit] [output.xlsx] [days_back]\n\n"
        "  Batch Automated Excel Run (File Path Manifest array mapping):\n"
        "    python transfer_news_analyzer.py --excel targets.txt [limit] [output.xlsx] [days_back]\n\n"
        "  days_back parameter: Specifies validation window (Defaults to 14 days).\n"
        "                       Note: Feed aggregators might hold volatile horizons; long historic depths\n"
        "                       rely primarily on persistent local archive buildup across run instances."
    )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        _print_usage()
        sys.exit(1)

    try:
        if sys.argv[1] == "--excel":
            if len(sys.argv) < 3:
                _print_usage()
                sys.exit(1)

            player_arg = sys.argv[2]
            tweet_limit = int(sys.argv[3]) if len(sys.argv) > 3 else 20
            output_path = sys.argv[4] if len(sys.argv) > 4 else "transfer_report_manifest.xlsx"
            days_back = int(sys.argv[5]) if len(sys.argv) > 5 else 14
            hours_back = days_back * 24

            names = _read_player_list(player_arg)
            if not names:
                logger.error("No valid player identities detected in terminal arguments.")
                sys.exit(1)

            reports = run_batch_reports(names, limit=tweet_limit, hours_back=hours_back)
            export_to_excel(reports, output_path)
            print(f"\nCompleted analytics processing for {len(reports)} profiles. Target output: {output_path}\n")

        else:
            name = sys.argv[1]
            tweet_limit = int(sys.argv[2]) if len(sys.argv) > 2 else 20
            days_back = int(sys.argv[3]) if len(sys.argv) > 3 else 14
            hours_back = days_back * 24

            report = run_transfer_report(name, limit=tweet_limit, hours_back=hours_back)
            print("\n" + _format_report_markdown(report) + "\n")

    except EnvironmentError as e:
        logger.error(f"Configuration profile setup error: {e}")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Unhandled system engine failure: {e}")
        sys.exit(1)
