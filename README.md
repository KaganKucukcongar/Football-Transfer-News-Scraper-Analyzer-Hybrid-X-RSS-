# Football Transfer News Scraper & Analyzer (Hybrid: X + RSS)

An advanced, production-ready football transfer news aggregation and analytical pipeline. This system leverages a multi-tiered fallback architecture to harvest real-time signals from **X (formerly Twitter)** and curated mainstream **RSS sports feeds**, cross-references current valuation baselines via **Transfermarkt**, caches historical timelines into a localized repository, and utilizes **Google Gemini (LLM)** to deliver deterministic, structured insights.

---

## 🚀 Key Features

- **Hybrid Data Harvesting**: Seamlessly blends rapid social pulses (X/Twitter) with vetted sports journalism (Mainstream RSS feeds).
- **Multi-Tiered X Fallback Pipeline**: 
  1. `twitterapi.io` *(Primary)*: Premium, login-free, high-stability third-party endpoint.
  2. `twikit` *(Secondary)*: Account session-based fallback *(Note: Impacted by X server-side changes since March 2026)*.
  3. `ntscraper` *(Tertiary)*: Free Nitter-instance parsing network.
- **Automated Transfermarkt Integration**: Dynamically matches and extracts club baselines, market valuations, contract expirations, and age metrics via BeautifulSoup-driven card parsing.
- **Smart Local Archiving**: Caches real-time chronological snapshots into a local JSON registry to prevent data loss and support extensive historical analysis.
- **LLM Cognitive Synthesis**: Uses `gemini-2.5-flash` with strict JSON schema enforcement to score verification confidence and audit source reliability.
- **Flexible Exporters**: Supports clear terminal Markdown printouts for single targets and beautifully formatted, color-coded Excel workbooks for batch lists.

---

## 🛠️ Installation & Setup

### 1. Clone the Repository
git clone [https://github.com/kagankucukcongar/transfer-news-analyzer.git](https://github.com/kagankucukcongar/transfer-news-analyzer.git)
cd transfer-news-analyzer

2. Install Required Modules

pip install twikit ntscraper google-genai python-dotenv openpyxl feedparser requests beautifulsoup4

3. Environment Configuration
Create a .env file in the root directory of the project and populate it with your respective keys and credentials (see .env.example for reference):


# X / Twitter API Key (Highly Recommended)
TWITTERAPI_IO_KEY=your_twitterapi_io_key_here

# X Account Credentials (Used for twikit fallback layer)
TWITTER_USERNAME=your_x_username
TWITTER_EMAIL=your_x_email
TWITTER_PASSWORD=your_x_password
TWIKIT_COOKIES_FILE=twikit_cookies.json

# Gemini AI Gateway Configuration
GEMINI_API_KEY=your_gemini_api_key_here
LLM_MODEL=gemini-2.5-flash

# Local Repository Storage Path
NEWS_ARCHIVE_FILE=news_archive.json

📊 Operational ArchitectureThe processing pipeline evaluates incoming data points using pre-vetted institutional reliability guidelines:Trust CategoryConfidence IndexRepresentative BenchmarksOperational DescriptionTier 190% - 100%Fabrizio Romano, David Ornstein, BBC Sport, Sky SportsMainstream networks & reporters with flawless track records.Tier 270% - 89%Mirror Sport, 90min, Daily Mail, Club Beat ReportersReliable regional channels; highly accurate but susceptible to premature claims.Tier 340% - 69%CaughtOffside, Fan Communities, AggregatorsUnverified second-hand summaries; highly vulnerable to pure gossip.Tier 50% - 39%Anonymous Profiles, Parody Accounts, Rumor PagesUntraceable origin markers; mostly fictional speculation.
