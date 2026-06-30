"""
RSS Feed Health Check
=====================
Quickly checks the connectivity and status of each configured RSS feed.
Run with: python test_rss_feeds.py
"""

import feedparser

# Prevent blocking by mimicking a standard browser agent
feedparser.USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 transfer-news-analyzer/1.0"
)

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

# Print table header
print(f"{'Source':<22} {'HTTP':<6} {'Status':<10} {'Count':<14} First Entry Title")
print("-" * 100)

for name, url in RSS_FEEDS:
    try:
        feed = feedparser.parse(url)
        status = getattr(feed, "status", "?")
        bozo = getattr(feed, "bozo", False)
        entries = getattr(feed, "entries", [])

        status_msg = "BROKEN" if (bozo and not entries) else "OK"
        first_title = entries[0].get("title", "")[:50] if entries else "No entries found"

        print(f"{name:<22} {str(status):<6} {status_msg:<10} {len(entries):<14} {first_title}")
    except Exception as e:
        print(f"{name:<22} {'ERR':<6} {'ERROR':<10} {'-':<14} {e}")