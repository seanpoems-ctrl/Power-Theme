import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows encoding fix
"""
scraper.py — 美股強勢主題篩選器數據爬蟲 v4
Theme → Sub-theme → Stocks  hierarchical scan from Finviz Screener
產出 public/thematic_data.json
"""

import json
import os
import re
import time
import random
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

import requests
from bs4 import BeautifulSoup
import exchange_calendars as xcals

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

CI = os.environ.get("CI") == "true"

TOP_THEMES = 5
TOP_SUBTHEMES_PER_THEME = 5
TOP_STOCKS_PER_SUBTHEME = 10

# Tradeable-universe preference (swing criteria): stocks meeting these are
# picked first within each sub-theme; remaining slots backfill from the rest
# so sub-themes never come back empty.
PREF_MIN_AVG_DOLLAR_VOL = 300_000_000   # price × avg_volume ≥ $300M
PREF_MIN_ADR_PCT        = 5.0           # ADR ≥ 5% (applied post detail-fetch)

def _load_config_json(filename: str) -> dict:
    p = Path(__file__).parent / "config" / filename
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# Hardcoded themes not available as Finviz industry groups — edit config/hardcoded_themes.json
HARDCODED_THEMES: dict[str, list[str]] = _load_config_json("hardcoded_themes.json")

_NYSE = xcals.get_calendar("XNYS")


def is_trading_day(d: date | None = None) -> bool:
    if d is None:
        d = date.today()
    try:
        return _NYSE.is_session(d.isoformat())
    except Exception:
        return d.weekday() < 5


def last_trading_date(d: date | None = None) -> date:
    if d is None:
        d = date.today()
    try:
        prev = _NYSE.previous_session(d.isoformat())
        return prev.date()
    except Exception:
        d -= timedelta(days=1)
        while not is_trading_day(d):
            d -= timedelta(days=1)
        return d


def _last_completed_session(now_et: datetime) -> date:
    """Most recent NYSE session whose regular-hours close (4:00 PM ET) has
    already happened, as of `now_et`. Used to pin index/futures readings to
    an actual finalized close instead of a still-forming bar."""
    d = now_et.date()
    if now_et.hour >= 16 and is_trading_day(d):
        return d
    return last_trading_date(d)


def parse_pct(s: str) -> float | None:
    if not s or s == "-":
        return None
    try:
        return float(s.replace("%", "").replace(",", "").strip())
    except ValueError:
        return None


def parse_market_cap_b(s: str) -> float | None:
    """Parse Finviz market cap string ('8.26B', '467.80M', '1.23T') → float in billions."""
    if not s or s in ("-", ""):
        return None
    s = s.strip().upper()
    try:
        if s.endswith("T"):
            return round(float(s[:-1]) * 1_000, 3)   # trillions → billions
        if s.endswith("B"):
            return round(float(s[:-1]), 3)
        if s.endswith("M"):
            return round(float(s[:-1]) / 1_000, 3)
        if s.endswith("K"):
            return round(float(s[:-1]) / 1_000_000, 3)
        return round(float(s.replace(",", "")) / 1e9, 3)
    except ValueError:
        return None


def parse_vol(s: str) -> int:
    s = s.strip().upper()
    try:
        if s.endswith("B"):
            return int(float(s[:-1]) * 1e9)
        if s.endswith("M"):
            return int(float(s[:-1]) * 1e6)
        if s.endswith("K"):
            return int(float(s[:-1]) * 1e3)
        return int(float(s.replace(",", "")))
    except ValueError:
        return 0


def _sleep():
    lo, hi = (0.35, 0.7) if CI else (0.8, 1.6)
    time.sleep(random.uniform(lo, hi))


# ──────────────────────────────────────────────────────────────
# Industry → Parent Theme Mapping  (144 Finviz industries → ~20 themes)
# ──────────────────────────────────────────────────────────────

INDUSTRY_TO_THEME = {
    # ── Artificial Intelligence ──
    "Internet Content & Information": "Artificial Intelligence",
    "Advertising Agencies": "Artificial Intelligence",

    # ── Cloud Computing ──
    "Software - Infrastructure": "Cloud Computing",
    "Information Technology Services": "Cloud Computing",

    # ── Software ──
    "Software - Application": "Software",
    "Electronic Gaming & Multimedia": "Software",

    # ── Semiconductors ──
    "Semiconductors": "Semiconductors",
    "Semiconductor Equipment & Materials": "Semiconductors",

    # ── Hardware ──
    "Computer Hardware": "Hardware",
    "Consumer Electronics": "Hardware",

    # ── Cybersecurity ──
    "Security & Protection Services": "Cybersecurity",

    # ── Communication Equipment / Telecom ──
    "Communication Equipment": "Telecommunications",
    "Telecom Services": "Telecommunications",

    # ── Electric Vehicles ──
    "Auto Manufacturers": "Electric Vehicles",
    "Auto Parts": "Electric Vehicles",

    # ── Defense & Aerospace ──
    "Aerospace & Defense": "Defense & Aerospace",

    # ── Healthcare & Biotech ──
    "Biotechnology": "Healthcare & Biotech",
    "Drug Manufacturers - General": "Healthcare & Biotech",
    "Drug Manufacturers - Specialty & Generic": "Healthcare & Biotech",
    "Medical Devices": "Healthcare & Biotech",
    "Medical Instruments & Supplies": "Healthcare & Biotech",
    "Health Information Services": "Healthcare & Biotech",
    "Diagnostics & Research": "Healthcare & Biotech",

    # ── Healthcare Services ──
    "Healthcare Plans": "Healthcare Services",
    "Pharmaceutical Retailers": "Healthcare Services",
    "Medical Care Facilities": "Healthcare Services",
    "Medical Distribution": "Healthcare Services",

    # ── Fintech ──
    "Banks - Diversified": "Fintech",
    "Banks - Regional": "Fintech",
    "Capital Markets": "Fintech",
    "Financial Data & Stock Exchanges": "Fintech",
    "Asset Management": "Fintech",
    "Credit Services": "Fintech",
    "Financial Conglomerates": "Fintech",
    "Mortgage Finance": "Fintech",

    # ── Insurance ──
    "Insurance - Life": "Insurance",
    "Insurance - Property & Casualty": "Insurance",
    "Insurance - Diversified": "Insurance",
    "Insurance - Reinsurance": "Insurance",
    "Insurance - Specialty": "Insurance",
    "Insurance Brokers": "Insurance",

    # ── Energy Traditional ──
    "Oil & Gas E&P": "Energy Traditional",
    "Oil & Gas Integrated": "Energy Traditional",
    "Oil & Gas Midstream": "Energy Traditional",
    "Oil & Gas Refining & Marketing": "Energy Traditional",
    "Oil & Gas Equipment & Services": "Energy Traditional",
    "Oil & Gas Drilling": "Energy Traditional",

    # ── Nuclear & Coal ──
    "Uranium": "Nuclear & Coal",
    "Thermal Coal": "Nuclear & Coal",
    "Coking Coal": "Nuclear & Coal",

    # ── Utilities ──
    "Utilities - Regulated Electric": "Utilities",
    "Utilities - Regulated Gas": "Utilities",
    "Utilities - Diversified": "Utilities",
    "Utilities - Independent Power Producers": "Utilities",

    # ── Energy Renewable ──
    "Solar": "Energy Renewable",
    "Utilities - Renewable": "Energy Renewable",

    # ── Commodities Metals ──
    "Gold": "Commodities Metals",
    "Silver": "Commodities Metals",
    "Copper": "Commodities Metals",
    "Steel": "Commodities Metals",
    "Aluminum": "Commodities Metals",
    "Other Industrial Metals & Mining": "Commodities Metals",
    "Other Precious Metals & Mining": "Commodities Metals",

    # ── Materials & Mining ──
    "Specialty Chemicals": "Materials & Mining",
    "Chemicals": "Materials & Mining",
    "Building Materials": "Materials & Mining",
    "Lumber & Wood Production": "Materials & Mining",
    "Paper & Paper Products": "Materials & Mining",
    "Packaging & Containers": "Materials & Mining",
    "Metal Fabrication": "Materials & Mining",

    # ── Agriculture & Food ──
    "Farm Products": "Agriculture & Food",
    "Agricultural Inputs": "Agriculture & Food",
    "Packaged Foods": "Agriculture & Food",
    "Confectioners": "Agriculture & Food",
    "Food Distribution": "Agriculture & Food",
    "Grocery Stores": "Agriculture & Food",

    # ── Consumer Goods ──
    "Specialty Retail": "Consumer Goods",
    "Apparel Retail": "Consumer Goods",
    "Home Improvement Retail": "Consumer Goods",
    "Luxury Goods": "Consumer Goods",
    "Apparel Manufacturing": "Consumer Goods",
    "Footwear & Accessories": "Consumer Goods",
    "Department Stores": "Consumer Goods",
    "Furnishings, Fixtures & Appliances": "Consumer Goods",
    "Personal Services": "Consumer Goods",
    "Textile Manufacturing": "Consumer Goods",
    "Household & Personal Products": "Consumer Goods",
    "Beverages - Non-Alcoholic": "Consumer Goods",
    "Beverages - Brewers": "Consumer Goods",
    "Beverages - Wineries & Distilleries": "Consumer Goods",
    "Discount Stores": "Consumer Goods",
    "Tobacco": "Consumer Goods",

    # ── Digital Entertainment ──
    "Entertainment": "Digital Entertainment",
    "Gambling": "Digital Entertainment",
    "Resorts & Casinos": "Digital Entertainment",
    "Publishing": "Digital Entertainment",
    "Broadcasting": "Digital Entertainment",

    # ── Transportation & Logistics ──
    "Railroads": "Transportation & Logistics",
    "Trucking": "Transportation & Logistics",
    "Airlines": "Transportation & Logistics",
    "Airports & Air Services": "Transportation & Logistics",
    "Marine Shipping": "Transportation & Logistics",
    "Integrated Freight & Logistics": "Transportation & Logistics",

    # ── Industrial Automation ──
    "Specialty Industrial Machinery": "Industrial Automation",
    "Farm & Heavy Construction Machinery": "Industrial Automation",

    # ── Industrials ──
    "Industrial Distribution": "Industrials",
    # moved from Semiconductors (electronic components/distribution ≠ chip design)
    "Electronic Components": "Industrials",
    "Scientific & Technical Instruments": "Industrials",
    "Electronics & Computer Distribution": "Industrials",
    "Electrical Equipment & Parts": "Industrials",
    "Building Products & Equipment": "Industrials",
    "Engineering & Construction": "Industrials",
    "Conglomerates": "Industrials",
    "Rental & Leasing Services": "Industrials",
    "Consulting Services": "Industrials",
    "Staffing & Employment Services": "Industrials",
    "Tools & Accessories": "Industrials",
    "Business Equipment & Supplies": "Industrials",
    "Specialty Business Services": "Industrials",
    "Education & Training Services": "Industrials",

    # ── Environmental Sustainability ──
    "Waste Management": "Environmental Sustainability",
    "Pollution & Treatment Controls": "Environmental Sustainability",
    "Utilities - Regulated Water": "Environmental Sustainability",

    # ── Real Estate & REITs ──
    "REIT - Diversified": "Real Estate & REITs",
    "REIT - Industrial": "Real Estate & REITs",
    "REIT - Office": "Real Estate & REITs",
    "REIT - Residential": "Real Estate & REITs",
    "REIT - Retail": "Real Estate & REITs",
    "REIT - Healthcare Facilities": "Real Estate & REITs",
    "REIT - Hotel & Motel": "Real Estate & REITs",
    "REIT - Mortgage": "Real Estate & REITs",
    "REIT - Specialty": "Real Estate & REITs",
    "Real Estate Services": "Real Estate & REITs",
    "Real Estate - Development": "Real Estate & REITs",
    "Real Estate - Diversified": "Real Estate & REITs",
    "Residential Construction": "Real Estate & REITs",

    # ── Media & Entertainment (legacy) ──
    "Internet Retail": "E-Commerce",
    "Leisure": "Consumer Goods",

    # moved from Electric Vehicles (dealerships/RVs ≠ EV pure-play)
    "Auto & Truck Dealerships": "Consumer Goods",
    "Recreational Vehicles": "Consumer Goods",

    # moved from Transportation & Logistics (hospitality ≠ freight)
    "Travel Services": "Consumer Goods",
    "Lodging": "Consumer Goods",
    "Restaurants": "Consumer Goods",

    # ── Shell ──
    "Shell Companies": "Other",
}

# fine_theme is the 29-bucket, ETF-price-based taxonomy Theme Leaderboard
# (etf_rs_builder.py / public/etf_metadata.json) already groups by — the
# reconciliation target so Industry Matrix, Theme Leaderboard, and Thematic
# Spotlight all rank/group the same way Theme Leaderboard does. Almost
# every INDUSTRY_TO_THEME name already equals a fine_theme bucket name
# 1:1; only a handful of scanner-only themes (not present as their own
# fine_theme bucket in etf_metadata.json) need remapping to their closest
# Theme Leaderboard bucket.
THEME_TO_FINE_THEME_OVERRIDES = {
    "Hardware": "Semiconductors",
    "Neocloud": "Cloud Computing",
    "Quantum Computing": "Semiconductors",   # matches QTUM's own fine_theme in etf_metadata.json
}


def to_fine_theme(theme_name: str) -> str:
    return THEME_TO_FINE_THEME_OVERRIDES.get(theme_name, theme_name)

INDUSTRY_TO_SUBTHEME = {
    # Artificial Intelligence
    "Internet Content & Information": "Cloud",
    "Advertising Agencies": "Ads & Search",

    # Cloud Computing
    "Software - Infrastructure": "Infrastructure",
    "Information Technology Services": "Data Centers",

    # Software
    "Software - Application": "Enterprise",
    "Electronic Gaming & Multimedia": "Gaming",

    # Semiconductors
    "Semiconductors": "Compute",
    "Semiconductor Equipment & Materials": "Foundries",
    # moved to Industrials
    "Electronic Components": "Electronic Components",
    "Scientific & Technical Instruments": "Instruments",
    "Electronics & Computer Distribution": "Distribution",
    "Electrical Equipment & Parts": "Electronic Components",

    # Hardware
    "Computer Hardware": "Computing",
    "Consumer Electronics": "Consumer",

    # Cybersecurity
    "Security & Protection Services": "Physical Security",

    # Telecom
    "Communication Equipment": "Wireless",
    "Telecom Services": "Wireless",

    # Electric Vehicles
    "Auto Manufacturers": "Manufacturers",
    "Auto Parts": "Suppliers",
    # moved to Consumer Goods
    "Auto & Truck Dealerships": "Auto Retail",
    "Recreational Vehicles": "Leisure",

    # Defense & Aerospace
    "Aerospace & Defense": "Aviation",

    # Healthcare & Biotech
    "Biotechnology": "Genomics",
    "Drug Manufacturers - General": "Therapeutics",
    "Drug Manufacturers - Specialty & Generic": "Therapeutics",
    "Medical Devices": "Devices",
    "Medical Instruments & Supplies": "Devices",
    "Health Information Services": "Diagnostics",
    "Healthcare Plans": "Healthcare Plans",
    "Diagnostics & Research": "Diagnostics",
    "Pharmaceutical Retailers": "Therapeutics",
    "Medical Care Facilities": "Oncology",
    "Medical Distribution": "Diagnostics",

    # Fintech
    "Banks - Diversified": "Neobanks",
    "Banks - Regional": "Neobanks",
    "Capital Markets": "Trading",
    "Financial Data & Stock Exchanges": "Exchanges",
    "Asset Management": "Trading",
    "Insurance - Life": "Insurance",
    "Insurance - Property & Casualty": "Insurance",
    "Insurance - Diversified": "Insurance",
    "Insurance - Reinsurance": "Insurance",
    "Insurance - Specialty": "Insurance",
    "Insurance Brokers": "Insurance",
    "Credit Services": "Payments",
    "Financial Conglomerates": "IT & Data",
    "Mortgage Finance": "Lending",

    # Energy Traditional
    "Oil & Gas E&P": "Oil Production",
    "Oil & Gas Integrated": "Majors",
    "Oil & Gas Midstream": "Gas & LNG",
    "Oil & Gas Refining & Marketing": "Oil Refining",
    "Oil & Gas Equipment & Services": "Oil Services",
    "Oil & Gas Drilling": "Oil Production",
    "Uranium": "Nuclear",
    "Thermal Coal": "Thermal",
    "Coking Coal": "Thermal",
    "Utilities - Regulated Electric": "Utilities",
    "Utilities - Regulated Gas": "Utilities",
    "Utilities - Diversified": "Utilities",
    "Utilities - Independent Power Producers": "Utilities",

    # Energy Renewable
    "Solar": "Solar",
    "Utilities - Renewable": "Utilities",

    # Commodities Metals
    "Gold": "Gold",
    "Silver": "Silver",
    "Copper": "Industrial",
    "Steel": "Industrial",
    "Aluminum": "Industrial",
    "Other Industrial Metals & Mining": "Industrial",
    "Other Precious Metals & Mining": "Precious",

    # Materials & Mining
    "Specialty Chemicals": "Chemicals",
    "Chemicals": "Chemicals",
    "Building Materials": "Materials",
    "Lumber & Wood Production": "Materials",
    "Paper & Paper Products": "Materials",
    "Packaging & Containers": "Packaging",
    "Metal Fabrication": "Metals",

    # Agriculture & Food
    "Farm Products": "Farming",
    "Agricultural Inputs": "Crop Inputs",
    "Packaged Foods": "Food",
    "Confectioners": "Food",
    "Food Distribution": "Food",
    "Grocery Stores": "Grocery",

    # Consumer Goods
    "Specialty Retail": "Retail",
    "Apparel Retail": "Apparel",
    "Home Improvement Retail": "Household",
    "Luxury Goods": "Luxury",
    "Apparel Manufacturing": "Apparel",
    "Footwear & Accessories": "Apparel",
    "Department Stores": "Retail",
    "Furnishings, Fixtures & Appliances": "Household",
    "Personal Services": "Services",
    "Textile Manufacturing": "Apparel",
    "Household & Personal Products": "Household",
    "Beverages - Non-Alcoholic": "Food",
    "Beverages - Brewers": "Food",
    "Beverages - Wineries & Distilleries": "Food",
    "Discount Stores": "Retail",
    "Tobacco": "Consumer",
    "Leisure": "Leisure",
    "Internet Retail": "E-Commerce",

    # Digital Entertainment
    "Entertainment": "Video",
    "Gambling": "Gambling",
    "Resorts & Casinos": "Gambling",
    "Publishing": "Media",
    "Broadcasting": "Media",

    # Transportation & Logistics
    "Railroads": "Rail",
    "Trucking": "Trucking",
    "Airlines": "Air Travel",
    "Airports & Air Services": "Air Travel",
    "Marine Shipping": "Maritime",
    "Integrated Freight & Logistics": "Logistics",
    # moved to Consumer Goods
    "Travel Services": "Travel",
    "Lodging": "Lodging",
    "Restaurants": "Food",

    # Industrial Automation
    "Specialty Industrial Machinery": "Robotics",
    "Farm & Heavy Construction Machinery": "Robotics",

    # Industrials
    "Industrial Distribution": "Distribution",
    "Building Products & Equipment": "Construction",
    "Engineering & Construction": "Construction",
    "Conglomerates": "Conglomerates",
    "Rental & Leasing Services": "Services",
    "Consulting Services": "Services",
    "Staffing & Employment Services": "Services",
    "Tools & Accessories": "Tools",
    "Business Equipment & Supplies": "Office",
    "Specialty Business Services": "Services",
    "Education & Training Services": "EdTech",

    # Environmental Sustainability
    "Waste Management": "Waste",
    "Pollution & Treatment Controls": "Air Quality",
    "Utilities - Regulated Water": "Water",

    # Real Estate & REITs
    "REIT - Diversified": "Diversified",
    "REIT - Industrial": "Industrial",
    "REIT - Office": "Office",
    "REIT - Residential": "Residential",
    "REIT - Retail": "Retail",
    "REIT - Healthcare Facilities": "Healthcare",
    "REIT - Hotel & Motel": "Hotel",
    "REIT - Mortgage": "Mortgage",
    "REIT - Specialty": "Specialty",
    "Real Estate Services": "Services",
    "Real Estate - Development": "Development",
    "Real Estate - Diversified": "Diversified",
    "Residential Construction": "Residential",
}


# ──────────────────────────────────────────────────────────────
# Ticker-level overrides — edit config/ticker_theme_override.json
# ──────────────────────────────────────────────────────────────
TICKER_THEME_OVERRIDE: dict[str, tuple[str, str]] = {
    k: tuple(v) for k, v in _load_config_json("ticker_theme_override.json").items()
}

# ──────────────────────────────────────────────────────────────
# Ticker extra sub-themes — edit config/ticker_extra_subthemes.json
# ──────────────────────────────────────────────────────────────
TICKER_EXTRA_SUBTHEMES: dict[str, list[tuple[str, str]]] = {
    k: [tuple(pair) for pair in pairs]
    for k, pairs in _load_config_json("ticker_extra_subthemes.json").items()
}

# ──────────────────────────────────────────────────────────────
# Finviz Themes Map — 40 parent themes from map.ashx?t=themes
# ──────────────────────────────────────────────────────────────

# Node ID prefix → parent theme name (from Finviz themes map JS bundle)
_THEME_MAP_PREFIXES = {
    "energyclean": "Energy Renewable",
    "energybase": "Energy Traditional",
    "commenergy": "Commodities Energy",
    "commmetals": "Commodities Metals",
    "commagri": "Commodities Agriculture",
    "cybersecurity": "Cybersecurity",
    "entertainment": "Digital Entertainment",
    "environmental": "Environmental Sustainability",
    "transportation": "Transportation & Logistics",
    "agriculture": "Agriculture & FoodTech",
    "realestate": "Real Estate & REITs",
    "blockchain": "Crypto & Blockchain",
    "automation": "Industrial Automation",
    "autonomous": "Autonomous Systems",
    "healthcare": "Healthcare & Biotech",
    "longevity": "Aging Population & Longevity",
    "nutrition": "Healthy Food & Nutrition",
    "biometrics": "Biometrics",
    "smarthome": "Smart Home",
    "wearables": "Wearables",
    "education": "Education Technology",
    "ecommerce": "E-commerce",
    "hardware": "Hardware",
    "software": "Software",
    "consumer": "Consumer Goods",
    "robotics": "Robotics",
    "nanotech": "Nanotechnology",
    "quantum": "Quantum Computing",
    "vareality": "Virtual & Augmented Reality",
    "bigdata": "Big Data",
    "defense": "Defense & Aerospace",
    "fintech": "FinTech",
    "telecom": "Telecommunications",
    "social": "Social Media",
    "cloud": "Cloud Computing",
    "space": "Space Tech",
    "semis": "Semiconductors",
    "evs": "Electric Vehicles",
    "iot": "Internet of Things",
    "ai": "Artificial Intelligence",
}

# URL param for each timeframe on Finviz themes map
_THEME_MAP_TIMEFRAMES = {
    "perf_1d": "",            # default (no param) = 1-day
    "perf_1w": "&st=w1",
    "perf_1m": "&st=w4",
    "perf_3m": "&st=w13",
    "perf_6m": "&st=w26",
}


def fetch_themes_map_performance() -> list[dict]:
    """Fetch all ~40 Finviz parent themes with 1D/1W/1M/3M/6M performance.

    Scrapes finviz.com/map.ashx?t=themes for each timeframe (5 HTTP requests).
    Returns list of dicts with name, perf_1d..perf_6m, rs_score, stage2_momentum.
    """
    import re

    base_url = "https://finviz.com/map.ashx?t=themes"
    # {theme_name: {perf_1d: float, ...}}
    theme_data: dict[str, dict[str, float]] = {}

    for perf_key, url_param in _THEME_MAP_TIMEFRAMES.items():
        url = base_url + url_param
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            r.raise_for_status()
            # Extract nodes JSON from FinvizInitCanvas({..., initialPerf: {"nodes": {...}, ...}})
            m = re.search(r'"nodes":(\{[^}]+\})', r.text)
            if not m:
                logger.warning(f"  Themes map: no nodes found for {perf_key}")
                continue
            nodes = json.loads(m.group(1))

            # Aggregate sub-theme nodes into parent themes
            parent_sums: dict[str, list[float]] = {}
            for node_id, perf_val in nodes.items():
                parent_name = None
                # Match longest prefix first (sorted by length desc)
                for prefix, name in sorted(_THEME_MAP_PREFIXES.items(), key=lambda x: -len(x[0])):
                    if node_id.startswith(prefix):
                        parent_name = name
                        break
                if parent_name is None:
                    continue
                if parent_name not in parent_sums:
                    parent_sums[parent_name] = []
                parent_sums[parent_name].append(perf_val)

            for name, vals in parent_sums.items():
                if name not in theme_data:
                    theme_data[name] = {}
                theme_data[name][perf_key] = round(sum(vals) / len(vals), 3)

            logger.info(f"  Themes map {perf_key}: {len(parent_sums)} themes from {len(nodes)} nodes")
        except Exception as e:
            logger.warning(f"  Themes map fetch failed for {perf_key}: {e}")
        _sleep()

    # Build results with RS score + Stage 2 badge
    perf_keys = ["perf_1d", "perf_1w", "perf_1m", "perf_3m", "perf_6m"]
    results = []
    for name, perfs in theme_data.items():
        # RS Score: 5% 1D + 15% 1W + 25% 1M + 30% 3M + 25% 6M
        rs_score = round(
            perfs.get("perf_1d", 0) * 0.05 +
            perfs.get("perf_1w", 0) * 0.15 +
            perfs.get("perf_1m", 0) * 0.25 +
            perfs.get("perf_3m", 0) * 0.30 +
            perfs.get("perf_6m", 0) * 0.25, 2)
        stage2 = all(perfs.get(k, 0) > 0 for k in perf_keys)
        results.append({
            "name": name,
            "rs_score": rs_score,
            "stage2_momentum": stage2,
            **{k: perfs.get(k, 0) for k in perf_keys},
        })

    results.sort(key=lambda t: t["rs_score"], reverse=True)
    logger.info(f"  Themes map: {len(results)} parent themes with performance data")
    return results


# ──────────────────────────────────────────────────────────────
# Fetch Industry Performance + Industry Codes
# ──────────────────────────────────────────────────────────────

def fetch_industry_performance() -> list[dict]:
    """Fetch performance data for all ~144 Finviz industries (single HTTP request)."""
    url = "https://finviz.com/groups.ashx?g=industry&v=140"
    r = requests.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    for t in soup.find_all("table"):
        rows = t.find_all("tr")
        if len(rows) < 5:
            continue
        header = [td.get_text(strip=True) for td in rows[0].find_all(["td", "th"])]
        if "Name" not in header:
            continue
        # v=140 columns: No, Name, PerfW, PerfM, PerfQ, PerfHY, PerfY, PerfYTD, AvgVol, RelVol, Change, Volume
        industries = []
        for row in rows[1:]:
            cells = [td.get_text(strip=True) for td in row.find_all("td")]
            if len(cells) < 12:
                continue
            name = cells[1]
            parent = INDUSTRY_TO_THEME.get(name)
            if parent is None:
                logger.warning(f"  Unmapped industry: {name}")
                parent = "Other"
            industries.append({
                "name": name,
                "parent_theme": parent,
                "fine_theme": to_fine_theme(parent),
                "perf_1w": parse_pct(cells[2]),
                "perf_1m": parse_pct(cells[3]),
                "perf_3m": parse_pct(cells[4]),
                "perf_6m": parse_pct(cells[5]),
                "perf_1y": parse_pct(cells[6]),
                "perf_ytd": parse_pct(cells[7]),
                "perf_1d": parse_pct(cells[10]),  # "Change" column = today's %
            })
        logger.info(f"  Fetched {len(industries)} industries from Finviz groups")
        return industries
    return []


# ── Finviz screener: new site (2026-11) + legacy fallback ─────────────────────────────────────────────────────────────────────────────
# Finviz re-platformed its SCREENER: screener.ashx now 301-redirects to /screener/stocks, a different page (div "fv-table" grid instead of a <table>,
# no <select data-filter="ind"> list).  From GitHub's runners the legacy URL answers HTTP 403 for stretches (nightly runs of 11-14 / 11-16 / 11-18 / 11-24 died
# in discover_industry_codes).  Every screener call now asks the NEW URL first and falls back to the legacy one, and parses either layout.
FINVIZ_SCREENER_URLS = ("https://finviz.com/screener/stocks", "https://finviz.com/screener.ashx")


def _finviz_relay() -> tuple[str, dict] | None:
    """The Cloudflare Worker relay for the screener (cloudflare-worker/worker.js, route /finviz/screener/stocks), when a Worker URL is configured
    (FINVIZ_PROXY_URL, else the TV_PROXY_URL secret the chart proxy already uses).  GitHub's runners get HTTP 403 on finviz.com's screener for hours at a
    time (runs 2026-11-14 ... 11-25, incl. three retry runs in a row); Cloudflare's network is not blocked, so the relay is asked FIRST when configured.
    Returns (url prefix, extra headers) or None."""
    base = (os.environ.get("FINVIZ_PROXY_URL") or os.environ.get("TV_PROXY_URL") or "").strip().rstrip("/")
    if not base.startswith("http"):
        return None
    key = os.environ.get("FINVIZ_RELAY_KEY", "").strip()
    return f"{base}/finviz/screener/stocks", ({"x-relay-key": key} if key else {})


def _finviz_screener_get(query: str, timeout: int = 15, want_rows: bool = False):
    """GET the screener with `query` (e.g. "v=141&f=ind_biotechnology&r=21"); new URL first, legacy second.  want_rows=True also requires the page to
    contain stock rows (a block / challenge page answers 200 without any).  Returns the first usable response; raises the last error when none is."""
    last: Exception | None = None
    relay = _finviz_relay()
    attempts = ([(relay[0], relay[1])] if relay else []) + [(b, {}) for b in FINVIZ_SCREENER_URLS]
    for base, extra in attempts:
        # 2026-11-26: the new site renamed the industry filter key ind_ -> industry_ (f=ind_x answers 302 -> f=industry_x); ask for it directly, no extra hop.
        q = query.replace("f=ind_", "f=industry_") if "/screener/stocks" in base else query
        try:
            r = requests.get(f"{base}?{q}", headers={**HEADERS, **extra}, timeout=timeout + (15 if extra or base.endswith("/finviz/screener/stocks") else 0))
            r.raise_for_status()
            if want_rows and not _parse_screener_table(BeautifulSoup(r.text, "html.parser")):
                _t = re.search(r"<title>(.*?)</title>", r.text, re.S)
                last = ValueError(f"no stock rows from {base} (HTTP {r.status_code}, {len(r.text)} bytes, title={(_t.group(1).strip()[:80] if _t else None)!r}, final={r.url[:90]})")
                logger.warning(f"    Finviz screener {base.split('/')[-1]}: {last}")
                continue
            return r
        except Exception as exc:        # noqa: BLE001
            last = exc
            logger.warning(f"    Finviz screener {'relay' if base.endswith('/finviz/screener/stocks') and 'finviz.com' not in base else base.split('/')[-1]} failed: {exc}")
    raise last if last else RuntimeError("no Finviz screener URL")


def _industry_filter_code(name: str) -> str:
    """Finviz's filter value for an industry: lowercase letters/digits only ("Software - Application" -> "softwareapplication").
    Checked 2026-11-25 against the new screener for all 144 industries (every one returned stocks)."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _parse_screener_grid(soup) -> list[dict]:
    """The new screener (v=141, "Performance" view): rows are <div role="row"> with <div role="gridcell" data-column-id="...">; the real ticker is on the row
    (data-row-key) - the ticker cell's text has a logo letter prepended."""
    stocks = []
    for row in soup.find_all(attrs={"role": "row"}):
        cells = {c.get("data-column-id"): c.get_text(strip=True) for c in row.find_all(attrs={"role": "gridcell"})}
        if not cells or "ticker" not in cells:
            continue
        ticker = (row.get("data-row-key") or "").upper()
        if not ticker:
            link = row.find("a", href=True)
            m = re.search(r"[?&]t=([A-Za-z.\-]+)", link["href"]) if link else None
            ticker = m.group(1).upper() if m else cells["ticker"]
        stocks.append({
            "ticker": ticker,
            "perf_1w": parse_pct(cells.get("perf1w", "")),
            "perf_1m": parse_pct(cells.get("perf4w", "")),
            "perf_3m": parse_pct(cells.get("perf13w", "")),
            "perf_6m": parse_pct(cells.get("perf26w", "")),
            "perf_ytd": parse_pct(cells.get("perfYtd", "")),
            "avg_volume": parse_vol(cells.get("averageVolume", "")),
            "price": float((cells.get("price") or "0").replace(",", "").replace("-", "0") or "0"),
            "change_pct": parse_pct(cells.get("change", "")) or 0,
            "volume": parse_vol(cells.get("volume", "")),
        })
    return stocks


def discover_industry_codes(names: list[str] | None = None) -> dict[str, str]:
    """Return {display_name: filter_code} for all Finviz industries.  The legacy screener page listed them in a <select>; the new page does not, so
    when the page can't be read (403, new layout) the codes are derived from `names` (the industry names from the groups page) - no request needed."""
    codes: dict[str, str] = {}
    try:
        r = requests.get("https://finviz.com/screener.ashx?v=141", headers=HEADERS, timeout=15)
        r.raise_for_status()
        sel = BeautifulSoup(r.text, "html.parser").find("select", {"data-filter": "ind"})
        if sel:
            for opt in sel.find_all("option"):
                v = opt.get("value", "")
                if v:
                    codes[opt.get_text(strip=True)] = v
    except Exception as exc:        # noqa: BLE001
        logger.warning(f"  Industry code page unavailable ({exc}) - deriving codes from the industry names")
    if codes:
        logger.info(f"  Discovered {len(codes)} industry filter codes (legacy page)")
        return codes
    if names:
        codes = {n: _industry_filter_code(n) for n in names}
        logger.info(f"  Derived {len(codes)} industry filter codes from the groups page")
    return codes


def aggregate_theme_performance(industries: list[dict]) -> list[dict]:
    """Group industries by parent theme, compute avg performance + RS score."""
    from collections import defaultdict
    theme_groups = defaultdict(list)
    for ind in industries:
        theme_groups[ind["parent_theme"]].append(ind)

    perf_keys = ["perf_1d", "perf_1w", "perf_1m", "perf_3m", "perf_6m"]
    results = []
    for theme_name, inds in theme_groups.items():
        if theme_name == "Other":
            continue
        avg_perfs = {}
        for k in perf_keys:
            vals = [i[k] for i in inds if i.get(k) is not None]
            avg_perfs[k] = round(sum(vals) / len(vals), 2) if vals else 0

        # Weighted RS Score: 5% 1D + 15% 1W + 25% 1M + 30% 3M + 25% 6M
        rs_score = round(
            avg_perfs.get("perf_1d", 0) * 0.05 +
            avg_perfs.get("perf_1w", 0) * 0.15 +
            avg_perfs.get("perf_1m", 0) * 0.25 +
            avg_perfs.get("perf_3m", 0) * 0.30 +
            avg_perfs.get("perf_6m", 0) * 0.25, 2)

        # Stage 2 Momentum: positive across ALL 5 timeframes
        stage2 = all(avg_perfs.get(k, 0) > 0 for k in perf_keys)

        results.append({
            "name": theme_name,
            "industries": [i["name"] for i in inds],
            "n_industries": len(inds),
            "rs_score": rs_score,
            "stage2_momentum": stage2,
            **avg_perfs,
        })

    results.sort(key=lambda t: t["rs_score"], reverse=True)
    return results


def _build_hardcoded_theme_entry(theme_name: str, tickers: list[str]) -> dict | None:
    """Build a theme_rankings-style entry for a hardcoded ticker list using yfinance.

    Uses the median across tickers (not mean) so a single squeeze/outlier stock
    can't drag a small hardcoded group to the top of the overall theme ranking.
    """
    try:
        import statistics
        import yfinance as yf
        hist = yf.download(tickers, period="7mo", interval="1d",
                           auto_adjust=True, progress=False, group_by="ticker")

        perf_keys = ["perf_1d", "perf_1w", "perf_1m", "perf_3m", "perf_6m"]
        trading_days = {"perf_1d": 2, "perf_1w": 5, "perf_1m": 21, "perf_3m": 63, "perf_6m": 126}

        all_perfs: dict[str, list[float]] = {k: [] for k in perf_keys}
        for ticker in tickers:
            try:
                col = hist[ticker]["Close"].dropna() if len(tickers) > 1 else hist["Close"].dropna()
                if len(col) < 3:
                    continue
                for k, days in trading_days.items():
                    if len(col) >= days:
                        pct = (col.iloc[-1] / col.iloc[-days] - 1) * 100
                        all_perfs[k].append(float(pct))
            except Exception:
                continue

        avg_perfs = {}
        for k in perf_keys:
            vals = all_perfs[k]
            avg_perfs[k] = round(statistics.median(vals), 2) if vals else 0.0

        rs_score = round(
            avg_perfs.get("perf_1d", 0) * 0.05 +
            avg_perfs.get("perf_1w", 0) * 0.15 +
            avg_perfs.get("perf_1m", 0) * 0.25 +
            avg_perfs.get("perf_3m", 0) * 0.30 +
            avg_perfs.get("perf_6m", 0) * 0.25, 2)

        stage2 = all(avg_perfs.get(k, 0) > 0 for k in perf_keys)

        logger.info(f"  Hardcoded '{theme_name}': RS={rs_score:+.2f}  "
                    f"1D={avg_perfs['perf_1d']:+.1f}%  1W={avg_perfs['perf_1w']:+.1f}%  "
                    f"1M={avg_perfs['perf_1m']:+.1f}%  3M={avg_perfs['perf_3m']:+.1f}%  "
                    f"6M={avg_perfs['perf_6m']:+.1f}%")
        return {
            "name": theme_name,
            "industries": [theme_name],
            "n_industries": 1,
            "rs_score": rs_score,
            "stage2_momentum": stage2,
            "_hardcoded": True,
            "_tickers": tickers,
            **avg_perfs,
        }
    except Exception as e:
        logger.warning(f"  Hardcoded theme '{theme_name}' failed: {e}")
        return None


# ──────────────────────────────────────────────────────────────
# Screener table parser
# ──────────────────────────────────────────────────────────────

def _parse_screener_table(soup) -> list[dict]:
    for t in soup.find_all("table"):
        rows = t.find_all("tr")
        if len(rows) < 2:
            continue
        header = [td.get_text(strip=True) for td in rows[0].find_all(["td", "th"])]
        if "No." not in header or "Ticker" not in header:
            continue
        stocks = []
        for row in rows[1:]:
            tds = row.find_all("td")
            cells = [td.get_text(strip=True) for td in tds]
            if len(cells) < 18:
                continue
            # Finviz v=141 columns (18 total):
            # 0:No 1:Ticker 2:PerfW 3:PerfM 4:PerfQ 5:PerfHY 6:PerfYTD
            # 7:PerfY 8:Perf3Y 9:Perf5Y 10:Perf10Y 11:VolW 12:VolM
            # 13:AvgVol 14:RelVol 15:Price 16:Change 17:Volume
            # Ticker: Finviz's 2026 screener prepends a logo-initial letter to the
            # cell (e.g. "A"+"AAPL" → "AAAPL" via get_text). Pull the real symbol
            # from the quote link href instead.
            ticker = cells[1]
            _link = tds[1].find("a", href=True)
            if _link:
                _m = re.search(r"[?&]t=([A-Za-z.\-]+)", _link["href"])
                if _m:
                    ticker = _m.group(1).upper()
            stocks.append({
                "ticker": ticker,
                "perf_1w": parse_pct(cells[2]),
                "perf_1m": parse_pct(cells[3]),
                "perf_3m": parse_pct(cells[4]),
                "perf_6m": parse_pct(cells[5]),
                "perf_ytd": parse_pct(cells[6]),
                "avg_volume": parse_vol(cells[13]),
                "price": float(cells[15].replace(",", "").replace("-", "0") or "0"),
                "change_pct": parse_pct(cells[16]) or 0,
                "volume": parse_vol(cells[17]),
            })
        return stocks
    return _parse_screener_grid(soup)


def fetch_screener_stocks(filter_key: str, filter_val: str, max_pages: int = 10) -> list[dict]:
    all_stocks: list[dict] = []
    for page in range(1, max_pages + 1):
        offset = (page - 1) * 20 + 1
        try:
            r = _finviz_screener_get(f"v=141&f={filter_key}_{filter_val}&r={offset}", want_rows=(page == 1))
        except Exception as e:       # noqa: BLE001
            logger.warning(f"    Screener fail: {e}")
            break
        page_stocks = _parse_screener_table(BeautifulSoup(r.text, "html.parser"))
        all_stocks.extend(page_stocks)
        if len(page_stocks) < 20:
            break
        _sleep()
    return all_stocks


# ──────────────────────────────────────────────────────────────
# Individual stock detail + sparkline
# ──────────────────────────────────────────────────────────────

PERF_MAP = {
    "Perf Day": "perf_1d", "Perf Week": "perf_1w", "Perf Month": "perf_1m",
    "Perf Quarter": "perf_3m", "Perf Half Y": "perf_6m", "Perf YTD": "perf_ytd",
}


def fetch_stock_detail(ticker: str) -> dict | None:
    url = f"https://finviz.com/quote.ashx?t={ticker}&ty=c&p=d&b=1"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
    except requests.RequestException:
        return None

    soup = BeautifulSoup(resp.text, "html.parser")
    # Finviz (2026 layout) renders the quote snapshot as a flat sequence of
    # <td class="snapshot-td2"> cells alternating label,value,label,value…  The old
    # single `snapshot-table2` row layout was split, so per-row pairing no longer
    # captures Price/SMA/Perf. Collect all snapshot cells in document order and pair
    # them sequentially.
    cells = soup.find_all("td", class_="snapshot-td2")
    if not cells:
        return None

    snap = {}
    for i in range(0, len(cells) - 1, 2):
        snap[cells[i].get_text(strip=True)] = cells[i + 1].get_text(strip=True)

    # Sector and Industry are in tab-link anchors with hrefs like f=sec_* and f=ind_*
    sector = ""
    industry = ""
    for a in soup.find_all("a", class_="tab-link"):
        href = a.get("href", "")
        if "f=sec_" in href:
            sector = a.get_text(strip=True)
        elif "f=ind_" in href:
            industry = a.get_text(strip=True)

    try:
        price = float(snap.get("Price", "0").replace(",", ""))
        if price <= 0:
            return None
        volume = parse_vol(snap.get("Volume", "0"))
        atr_s = (snap.get("ATR (14)") or snap.get("ATR") or "0").strip()
        try:
            atr = float(atr_s.replace(",", "") or "0")
        except ValueError:
            atr = 0.0
        adr_pct = round((atr / price) * 100, 2) if price > 0 and atr > 0 else 0.0

        company = ""
        for sel in ["a.tab-link", "h1"]:
            tag = soup.select_one(sel)
            if tag and tag.get_text(strip=True):
                company = tag.get_text(strip=True)
                break

        import re as _re
        def _parse_52w(s):
            # Finviz format: "71.54-1.12%" or "31.03127.97%" — extract leading number only
            m = _re.match(r"^([\d,]+\.\d{2})", (s or "").strip())
            try:
                return float(m.group(1).replace(",", "")) if m else 0.0
            except ValueError:
                return 0.0
        h52 = _parse_52w(snap.get("52W High"))
        l52 = _parse_52w(snap.get("52W Low"))
        avg_vol = parse_vol(snap.get("Avg Volume") or "0")
        dist_52w_high = round((price / h52 - 1) * 100, 2) if h52 > 0 else None
        rvol = round(volume / avg_vol, 2) if avg_vol > 0 else None

        result = {
            "ticker": ticker, "company": company, "price": round(price, 2),
            "change_pct": parse_pct(snap.get("Change", "0%")) or 0,
            "volume": volume, "dollar_volume": round(price * volume),
            "avg_dollar_volume": round(price * avg_vol) if avg_vol > 0 else 0,
            "adr_pct": adr_pct,
            "mkt_cap_b": parse_market_cap_b(snap.get("Market Cap", "")),
            "52w_high": round(h52, 2) if h52 > 0 else None,
            "52w_low": round(l52, 2) if l52 > 0 else None,
            "avg_volume": avg_vol,
            "dist_52w_high": dist_52w_high,
            "rvol": rvol,
            "sector": sector,
            "industry": industry,
        }
        for fk, jk in PERF_MAP.items():
            result[jk] = parse_pct(snap.get(fk, ""))
        for fk, jk in [("SMA20", "sma20_pct"), ("SMA50", "sma50_pct"), ("SMA200", "sma200_pct")]:
            result[jk] = parse_pct(snap.get(fk, "") or "")

        # Finviz snapshot-table2 has no "Perf Day" field; always fall back to Change%
        if result.get("perf_1d") is None:
            result["perf_1d"] = result["change_pct"]

        # perf_intraday (% vs today's own open) isn't available here — Finviz's
        # current quote-page snapshot table has "Prev Close"/"Price" but no "Open"
        # cell. Left unset; this path is only the fallback for tickers
        # _tv_batch_detail can't resolve, and TradingView's "open" field covers
        # the primary path.
        return result
    except (ValueError, TypeError):
        return None


def fetch_sparkline(ticker: str) -> dict:
    try:
        import yfinance as yf
        hist = yf.Ticker(ticker).history(period="6mo", interval="1d")
        if hist.empty or len(hist) < 2:
            return {"sparkline": [], "bars_30d": []}
        import math
        closes = [round(float(c), 2) for c in hist["Close"].tolist() if not math.isnan(c)]
        bars_30d = [
            {"h": round(float(r["High"]), 2), "l": round(float(r["Low"]), 2),
             "c": round(float(r["Close"]), 2), "v": int(r["Volume"])}
            for _, r in hist.tail(30).iterrows()
            if not (math.isnan(r["High"]) or math.isnan(r["Low"]) or math.isnan(r["Close"]))
        ]
        # SMA10 % — Finviz exposes SMA20/50/200 but not SMA10; compute it from
        # the daily closes (latest close vs 10-day mean) for the Buy/Sell Watch filters.
        sma10_pct = None
        if len(closes) >= 10:
            sma10 = sum(closes[-10:]) / 10
            if sma10 > 0:
                sma10_pct = round((closes[-1] / sma10 - 1) * 100, 2)
        return {"sparkline": closes, "bars_30d": bars_30d, "sma10_pct": sma10_pct}
    except Exception:
        return {"sparkline": [], "bars_30d": []}


def fetch_short_interest(ticker: str) -> float | None:
    """% of float sold short, via yfinance's quoteSummary (.info) — deliberately
    scoped to only the individually-scanned theme stocks (~250/night), not the
    full ETF-holdings universe (~1000+ tickers): Finviz has this data too (Short
    Float), but per-stock Finviz requests at that scale are exactly what
    rate-limited the GitHub Actions runner IP once before. yfinance .info is
    slower per call (~0.5s) than the batched OHLCV download, but stays within
    a bounded, already-per-stock-touched set."""
    try:
        import yfinance as yf
        pct = yf.Ticker(ticker).info.get("shortPercentOfFloat")
        return round(float(pct) * 100, 2) if pct is not None else None
    except Exception:
        return None


def _rolling_perf_from_closes(closes: list) -> dict:
    """Compute rolling-period returns from a list of daily closes (yfinance).
    Trading-day windows: 1d=1, 1w=5, 1m=21, 3m=63, 6m=126.
    Returns only the periods for which enough history exists."""
    result = {}
    if not closes or len(closes) < 2:
        return result
    last = closes[-1]
    windows = {"perf_1d": 1, "perf_1w": 5, "perf_1m": 21, "perf_3m": 63, "perf_6m": 126}
    for key, days in windows.items():
        if len(closes) > days:
            base = closes[-(days + 1)]
            if base and base > 0:
                result[key] = round((last / base - 1) * 100, 2)
    return result


def _classify_setup(bars_30d: list[dict], rvol: float | None) -> str | None:
    """'Flag' / 'Base' / 'Watch' — VCP-style setup classification from 30-day
    OHLCV bars ({"h","l","c","v"}), strongest signal first:
      Base  — tight 3-day range (<1.5%) AND volume dry-up (classic VCP base)
      Flag  — tight 3-day range alone (contraction, but volume hasn't dried up yet)
      Watch — an inside day alone (today's range inside yesterday's) — the
              weakest/earliest signal, worth a look but not yet a clean setup
    Returns None when no bars are available or none of the signals fire."""
    if not bars_30d or len(bars_30d) < 2:
        return None

    last3 = bars_30d[-3:]
    tight = False
    if len(last3) >= 3:
        hi = max(b["h"] for b in last3)
        lo = min(b["l"] for b in last3)
        tight = lo > 0 and (hi - lo) / lo < 0.015

    vdu = False
    if len(bars_30d) >= 10:
        prior9 = bars_30d[-10:-1]
        vol_avg = sum(b["v"] for b in prior9) / len(prior9)
        vdu = vol_avg > 0 and bars_30d[-1]["v"] < vol_avg * 0.5
    elif rvol is not None:
        vdu = rvol < 0.5

    today, prev = bars_30d[-1], bars_30d[-2]
    inside_day = today["h"] <= prev["h"] and today["l"] >= prev["l"]

    if tight and vdu:
        return "Base"
    if tight:
        return "Flag"
    if inside_day:
        return "Watch"
    return None


# ──────────────────────────────────────────────────────────────
# Market Condition (SPY + QQQ indicators)
# ──────────────────────────────────────────────────────────────

def _ema(closes: list, period: int):
    if len(closes) < period:
        return None
    k = 2.0 / (period + 1)
    val = sum(closes[:period]) / period
    for p in closes[period:]:
        val = p * k + val * (1 - k)
    return val


def _rsi(closes: list, period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains  = [d if d > 0 else 0.0 for d in deltas[-period:]]
    losses = [-d if d < 0 else 0.0 for d in deltas[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_gain / avg_loss), 2)


def _elite_status(price, sma10, sma20, sma50, sma200, rsi, breadth) -> str:
    """Classify index into Strong / Mediocre / Lagging / Weak per Elite Rubric."""
    # Strong: price > SMA10 > SMA20 > SMA50, breadth > 70%, RSI 60–80
    strong_smas = sma10 and sma20 and sma50 and price > sma10 > sma20 > sma50
    if strong_smas and (breadth is None or breadth > 70) and (rsi is None or 60 <= rsi <= 80):
        return "Strong"

    # Weak: price below SMA10, SMA20, SMA50 AND SMA200
    if (sma10 and price < sma10) and (sma20 and price < sma20) and \
       (sma50 and price < sma50) and (sma200 and price < sma200):
        return "Weak"

    # Lagging: price below SMA10, SMA20, SMA50 but still above SMA200, breadth < 40%
    if (sma10 and price < sma10) and (sma20 and price < sma20) and \
       (sma50 and price < sma50) and (sma200 and price > sma200) and \
       (breadth is None or breadth < 40):
        return "Lagging"

    # Mediocre: SMA10 has crossed below SMA20, but price still above SMA50 and SMA200
    if sma10 and sma20 and sma50 and sma200 and \
       sma10 < sma20 and price > sma50 and price > sma200:
        return "Mediocre"

    return "Neutral"


# Index ETF symbols → (TV symbol, scanner endpoint) — TradingView fallback used
# only when yfinance is unavailable. Cash ETFs (2026-09-22), not futures — see
# fetch_market_indicators.
_TV_SCAN_URL         = "https://scanner.tradingview.com/america/scan"
_TV_FUTURES_SCAN_URL = "https://scanner.tradingview.com/futures/scan"
_TV_INDEX_SYMBOL = {
    "SPY": ("AMEX:SPY",    _TV_SCAN_URL),
    "QQQ": ("NASDAQ:QQQ",  _TV_SCAN_URL),
    "IWM": ("AMEX:IWM",    _TV_SCAN_URL),
}
# Macro futures symbols for BTC / Gold / Oil via TradingView
_TV_MACRO_SYMBOL = {
    "btc": ("CME:BTC1!",   _TV_FUTURES_SCAN_URL),
    "gld": ("COMEX:GC1!",  _TV_FUTURES_SCAN_URL),
    "oil": ("NYMEX:CL1!",  _TV_FUTURES_SCAN_URL),
    "dxy": ("TVC:DXY",     _TV_SCAN_URL),
}


def _fetch_tradingview_index_snapshot(tv_symbol: str, scan_url: str = _TV_SCAN_URL) -> dict[str, float] | None:
    """Single-row snapshot: close, change%, RSI, SMAs, EMAs from TradingView."""
    try:
        resp = requests.post(
            scan_url,
            json={
                "symbols": {"tickers": [tv_symbol]},
                "columns": [
                    "close",
                    "change",
                    "RSI",
                    "SMA10",
                    "SMA20",
                    "SMA50",
                    "SMA200",
                    "EMA9",
                    "EMA21",
                    "EMA50",
                    "EMA200",
                ],
            },
            headers={"Content-Type": "application/json"},
            timeout=12,
        )
        resp.raise_for_status()
        rows = resp.json().get("data") or []
        if not rows or not rows[0].get("d"):
            return None
        d = rows[0]["d"]
        if len(d) < 11:
            return None
        keys = (
            "price",
            "change_pct",
            "rsi14",
            "sma10",
            "sma20",
            "sma50",
            "sma200",
            "ema9",
            "ema21",
            "ema50",
            "ema200",
        )
        out: dict[str, float] = {}
        for k, v in zip(keys, d):
            if v is None:
                return None
            out[k] = float(v)
        return out
    except Exception as e:
        logger.warning(f"  TradingView index scan failed [{tv_symbol}]: {e}")
        return None


def _fetch_market_indicators_yfinance(ticker: str, breadth: float | None = None) -> dict:
    """1y daily history from yfinance, pinned to the last FINALIZED NYSE
    session's close (SMA200 slope + EMA cross persistence).

    Called with cash ETF tickers (SPY/QQQ/IWM) — their daily bar is genuinely
    final at the 4PM ET close. Any bar dated after the last completed NYSE
    session is still dropped as a safety guard (e.g. if this runs mid-session
    before today's close exists yet), so this always reflects a true close
    regardless of what time of day the scrape runs. (Do not repurpose this for
    continuous futures tickers like ES=F/NQ=F — their daily bar keeps revising
    for the entire ET calendar day rather than finalizing at a fixed hour,
    which silently produced drifting numbers; see fetch_market_indicators.)
    """
    try:
        import yfinance as yf

        hist = yf.Ticker(ticker).history(period="1y", interval="1d")
        if hist.empty or len(hist) < 50:
            return {}
        # Drop any row with a NaN close BEFORE truncating to the target session.
        # Yahoo can return a not-yet-fully-backfilled row for the most recent
        # session for a couple hours after the 4PM close (observed: CI runs at
        # 6:45pm ET got price=NaN for SPY/QQQ/IWM, which then silently poisoned
        # the whole market_condition.spy/qqq payload with nulls). Dropping NaN
        # rows first means closes[-1] naturally falls back to the last
        # genuinely-valid close instead of propagating NaN.
        hist = hist[hist["Close"].notna()]
        if hist.empty or len(hist) < 50:
            return {}
        target = _last_completed_session(datetime.now(ZoneInfo("America/New_York")))
        hist = hist[hist.index.date <= target]
        if hist.empty or len(hist) < 50:
            return {}
        closes = [float(c) for c in hist["Close"].tolist()]
        price = closes[-1]
        sma10 = sum(closes[-10:]) / 10 if len(closes) >= 10 else None
        sma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
        sma50 = sum(closes[-50:]) / 50 if len(closes) >= 50 else None
        sma200 = sum(closes[-200:]) / 200 if len(closes) >= 200 else None
        sma200_20d = sum(closes[-220:-20]) / 200 if len(closes) >= 220 else None
        ema9  = _ema(closes, 9)
        ema21 = _ema(closes, 21)
        ema50 = _ema(closes, 50)
        ema200 = _ema(closes, 200)
        rsi14 = _rsi(closes, 14)
        change_pct = round((closes[-1] / closes[-2] - 1) * 100, 2) if len(closes) >= 2 else None
        sma50_pct = round((price / sma50 - 1) * 100, 2) if sma50 else None
        sma200_pct = round((price / sma200 - 1) * 100, 2) if sma200 else None
        slope_up = bool(sma200 > sma200_20d) if sma200 and sma200_20d else None

        index_status = _elite_status(price, sma10, sma20, sma50, sma200, rsi14, breadth)

        return {
            "price": round(price, 2),
            "change_pct": change_pct,
            "index_status": index_status,
            "breadth": breadth,
            "rsi14": rsi14,
            "sma50_pct": sma50_pct,
            "sma200_pct": sma200_pct,
            "sma200_slope_up": slope_up,
            "ema9": round(ema9, 2) if ema9 else None,
            "ema21": round(ema21, 2) if ema21 else None,
            "ema50": round(ema50, 2) if ema50 else None,
            "ema200": round(ema200, 2) if ema200 else None,
            "price_above_ema9": bool(price > ema9) if price and ema9 else None,
            "price_above_ema21": bool(price > ema21) if price and ema21 else None,
            "price_above_ema50": bool(price > ema50) if price and ema50 else None,
            "price_above_ema200": bool(price > ema200) if price and ema200 else None,
        }
    except Exception as e:
        logger.warning(f"  Market indicators (yfinance) for {ticker} failed: {e}")
        return {}


def fetch_market_indicators(ticker: str, breadth: float | None = None) -> dict:
    """Cash ETF metrics + Elite Regime, pinned to the last finalized 4PM ET close.

    2026-09-22: reverted from continuous futures (ES=F/NQ=F/RTY=F) back to the
    actual SPY/QQQ/IWM cash ETFs. The 2026-09-15 futures fix traded correctness
    for same-evening freshness, but Yahoo's daily bar for a continuous future
    keeps revising for the entire ET calendar day rather than truly finalizing
    at any fixed hour — _last_completed_session's "hour >= 16 ET" cutoff (built
    for cash-equity closes) let the scraper grab a still-drifting futures print
    and treat it as final, producing numbers that silently changed run to run
    (confirmed: QQQ's "finalized" 09-21 bar read 30870.25 at 10:42pm ET, then
    30784.75 after midnight — a ~0.3% swing in a bar that was supposed to be
    locked). Cash ETFs don't have this problem: their daily bar genuinely is
    final at the 4PM ET close, which is exactly what _last_completed_session
    was designed to detect. Freshness cost: the signal now reflects the actual
    close instead of a live evening snapshot, same as before the Sept 15 fix.
    """
    sym = (ticker or "").upper()
    primary = _fetch_market_indicators_yfinance(sym, breadth)
    if primary:
        logger.info(f"  {sym} market indicators (yfinance, finalized close): "
                    f"price={primary['price']} chg={primary['change_pct']}%")
        return primary

    logger.warning(f"  {sym} yfinance indicators unavailable — falling back to TradingView live scanner")
    tv_entry = _TV_INDEX_SYMBOL.get(sym)
    if tv_entry:
        tv_sym, scan_url = tv_entry
        raw = _fetch_tradingview_index_snapshot(tv_sym, scan_url)
        if raw:
            price = raw["price"]
            sma10, sma20, sma50, sma200 = raw["sma10"], raw["sma20"], raw["sma50"], raw["sma200"]
            rsi14 = raw["rsi14"]
            ema9, ema21, ema50, ema200 = raw["ema9"], raw["ema21"], raw["ema50"], raw["ema200"]
            sma50_pct = round((price / sma50 - 1) * 100, 2) if sma50 else None
            sma200_pct = round((price / sma200 - 1) * 100, 2) if sma200 else None
            index_status = _elite_status(price, sma10, sma20, sma50, sma200, rsi14, breadth)

            display_price = round(price, 2)
            display_change = round(raw["change_pct"], 2)
            logger.info(f"  {sym} market indicators (TradingView): price={display_price} chg={display_change:.2f}%")
            return {
                "price": display_price,
                "change_pct": display_change,
                "index_status": index_status,
                "breadth": breadth,
                "rsi14": round(rsi14, 2),
                "sma50_pct": sma50_pct,
                "sma200_pct": sma200_pct,
                "sma200_slope_up": None,
                "ema9": round(ema9, 2) if ema9 else None,
                "ema21": round(ema21, 2) if ema21 else None,
                "ema50": round(ema50, 2) if ema50 else None,
                "ema200": round(ema200, 2) if ema200 else None,
                "price_above_ema9": bool(price > ema9) if price and ema9 else None,
                "price_above_ema21": bool(price > ema21) if price and ema21 else None,
                "price_above_ema50": bool(price > ema50) if price and ema50 else None,
                "price_above_ema200": bool(price > ema200) if price and ema200 else None,
            }
    return {}


# Cash indices for the header ticker tape's SPX/NDX/DJI display (2026-09-22).
# Deliberately separate from _YF_FUTURES_TICKER / fetch_market_indicators:
# the market_condition signal (top banner, Market Pulse card) stays on
# continuous futures per the 2026-09-15 fix, since cash indices freeze
# outside 9:30-4:00 ET and would reintroduce the stale-at-close problem that
# fix solved. These are for on-screen price/%chg display only, where the
# user explicitly wants the real index print (accepting it freezes after
# the close) rather than the always-live futures proxy.
_YF_CASH_INDEX_TICKER = {"spx": "^GSPC", "ndx": "^NDX", "dji": "^DJI"}


def fetch_cash_indices() -> dict:
    """Latest price + day %chg for SPX/NDX/DJI cash indices (yfinance).

    No finalized-close truncation here (contrast _fetch_market_indicators_yfinance):
    cash indices don't trade overnight, so there's no forming/drifted bar to
    guard against — yfinance's "today" row is simply absent outside market
    hours and naturally holds the real closing print once the session ends.
    """
    import yfinance as yf

    result = {}
    for key, yf_ticker in _YF_CASH_INDEX_TICKER.items():
        try:
            hist = yf.Ticker(yf_ticker).history(period="5d", interval="1d")
            if hist.empty or len(hist) < 2:
                continue
            closes = [float(c) for c in hist["Close"].tolist()]
            price = closes[-1]
            change_pct = round((closes[-1] / closes[-2] - 1) * 100, 2)
            result[key] = {"price": round(price, 2), "change_pct": change_pct}
            logger.info(f"  {key.upper()} ({yf_ticker}): {price:.2f} {change_pct:+.2f}%")
        except Exception as e:
            logger.warning(f"  Cash index {key.upper()} ({yf_ticker}) failed: {e}")
    return result


def fetch_macro_assets() -> dict:
    """Fetch BTC / Gold / Oil futures via TradingView + Credit Spreads from FRED."""
    result: dict = {}
    for key, (tv_sym, scan_url) in _TV_MACRO_SYMBOL.items():
        try:
            raw = _fetch_tradingview_index_snapshot(tv_sym, scan_url)
            if raw:
                result[key] = {
                    "price": round(raw["price"], 2),
                    "change_pct": round(raw["change_pct"], 2),
                }
                logger.info(f"  {key.upper()} ({tv_sym}): {raw['price']:.2f} {raw['change_pct']:+.2f}%")
            else:
                logger.warning(f"  Macro asset {tv_sym}: no data from TradingView")
        except Exception as e:
            logger.warning(f"  Macro asset {tv_sym} failed: {e}")

    # Credit Spreads: ICE BofA HY Index OAS from FRED (BAMLH0A0HYM2)
    try:
        resp = requests.get(
            "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2",
            timeout=15,
        )
        resp.raise_for_status()
        lines = [
            l.strip() for l in resp.text.strip().split("\n")
            if l.strip() and not l.startswith("DATE")
        ]
        valid_lines = [l for l in lines if "." in l.split(",")[-1]]
        if len(valid_lines) >= 2:
            latest_val = float(valid_lines[-1].split(",")[1])
            prev_val = float(valid_lines[-2].split(",")[1])
            result["credit_spread"] = {
                "value": round(latest_val, 2),
                "change": round(latest_val - prev_val, 3),
            }
            logger.info(f"  Credit Spread (BAMLH0A0HYM2): {latest_val}% ({result['credit_spread']['change']:+.3f})")
    except Exception as e:
        logger.warning(f"  Credit spreads (FRED) failed: {e}")

    return result


def _market_signal(spy: dict, qqq: dict) -> str:
    """4-state EMA regime signal based on SPY & QQQ vs 9/21/50/200 EMA.

    green  – both SPY & QQQ price > EMA9 and > EMA21
    yellow – price < EMA9 & EMA21 (short-term pullback; above EMA50)
    orange – price < EMA9, EMA21, and EMA50 (medium-term correction)
    red    – price < EMA9, EMA21, EMA50, and EMA200 (macro bear)

    Uses the stronger of SPY/QQQ for the green check; worst of the two
    for the red/orange check (risk-off: take the more bearish signal).
    """
    def ema_state(d: dict) -> str:
        """Return regime for a single index based on price vs EMAs."""
        above9   = d.get("price_above_ema9")
        above21  = d.get("price_above_ema21")
        above50  = d.get("price_above_ema50")
        above200 = d.get("price_above_ema200")

        # Fallback: if EMA data missing, derive from SMA percentages
        if above9 is None and above21 is None:
            pct50  = d.get("sma50_pct")  or 0
            pct200 = d.get("sma200_pct") or 0
            if pct200 < 0:
                return "red"
            if pct50 < 0:
                return "orange"
            return "green"

        if above9 is False and above21 is False and above50 is False and above200 is False:
            return "red"
        if above9 is False and above21 is False and above50 is False:
            return "orange"
        if above9 is False and above21 is False:
            return "yellow"
        if above9 is True and above21 is True:
            return "green"
        # mixed (above one but not both) → yellow
        return "yellow"

    spy_state = ema_state(spy)
    qqq_state = ema_state(qqq)

    # Rank: green > yellow > orange > red
    rank = {"green": 3, "yellow": 2, "orange": 1, "red": 0}
    # Take the WORSE of the two indices (more conservative)
    return spy_state if rank[spy_state] <= rank[qqq_state] else qqq_state


# ──────────────────────────────────────────────────────────────
# RS Universe (S&P 500)
# ──────────────────────────────────────────────────────────────

def _build_sp500_rs_universe() -> tuple[dict[str, float], float | None, float | None, dict, dict | None, dict | None, dict | None, dict | None]:
    """Download S&P 500 1-year data. Returns (rs_dict, breadth_50d_pct, breadth_200d_pct, price_data)."""
    try:
        import pandas as pd
        import yfinance as yf
        from io import StringIO
        try:
            resp = requests.get(
                "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                headers=HEADERS, timeout=15
            )
            resp.raise_for_status()
            tables = pd.read_html(StringIO(resp.text))
            tickers = tables[0]["Symbol"].str.replace(".", "-", regex=False).tolist()
        except Exception:
            # Fallback: use GitHub-hosted CSV
            csv_resp = requests.get(
                "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
                timeout=15
            )
            lines = csv_resp.text.strip().split("\n")[1:]
            tickers = [line.split(",")[0].strip().replace(".", "-") for line in lines if line]
        logger.info(f"  Downloading {len(tickers)} S&P 500 stocks (15mo for 52W NH/NL + 200D breadth)...")
        data = yf.download(tickers, period="15mo", interval="1d", auto_adjust=True, progress=False)
        closes = data["Close"]
        valid = closes.dropna(thresh=int(len(closes) * 0.5), axis=1)

        # 6M RS performance: use last ~126 trading days to preserve RS calculation
        six_months_ago = pd.Timestamp.now(tz="UTC") - pd.DateOffset(months=6)
        idx = valid.index.tz_localize("UTC") if valid.index.tz is None else valid.index
        six_m = valid[idx >= six_months_ago]
        if len(six_m) >= 2:
            perf = ((six_m.iloc[-1] - six_m.iloc[0]) / six_m.iloc[0] * 100).dropna()
        else:
            perf = ((valid.iloc[-1] - valid.iloc[0]) / valid.iloc[0] * 100).dropna()

        # Compute S&P 500 breadth: % above SMA50/200 (used for SPY/QQQ breadth indicators)
        above_50 = above_200 = total_50 = total_200 = 0
        for col in valid.columns:
            col_data = valid[col].dropna()
            last = float(col_data.iloc[-1])
            if len(col_data) >= 50:
                total_50 += 1
                if last > float(col_data.iloc[-50:].mean()):
                    above_50 += 1
            if len(col_data) >= 200:
                total_200 += 1
                if last > float(col_data.iloc[-200:].mean()):
                    above_200 += 1
        breadth_50 = round(above_50 / total_50 * 100, 1) if total_50 > 0 else None
        breadth_200 = round(above_200 / total_200 * 100, 1) if total_200 > 0 else None
        logger.info(f"  S&P 500 breadth: {breadth_50}% above SMA50, {breadth_200}% above SMA200")
        # Also extract latest price + 1D change for prices.json
        price_data = {}
        for col in valid.columns:
            col_data = valid[col].dropna()
            if len(col_data) >= 2:
                price = float(col_data.iloc[-1])
                prev  = float(col_data.iloc[-2])
                price_data[str(col)] = {
                    "price": round(price, 2),
                    "change_pct": round((price - prev) / prev * 100, 2) if prev else None,
                }
        return perf.to_dict(), breadth_50, breadth_200, price_data
    except Exception as e:
        logger.warning(f"  S&P 500 RS universe failed: {e}")
        return {}, None, None, {}


def _extend_rs_universe_midsmall(rs_universe: dict[str, float]) -> dict[str, float]:
    """Broaden the RS rank universe with S&P 400 (mid) + S&P 600 (small) 6M returns.

    The thematic scan is dominated by high-ADR mid-caps; ranking them against
    the S&P 500 alone compresses everything into the 95–99 band. Returns a
    merged {ticker: perf_6m} dict (S&P 500 values win on overlap). Falls back
    to the input unchanged on any failure.
    """
    try:
        import yfinance as yf
        tickers: list[str] = []
        for url in (
            "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
            "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies",
        ):
            try:
                resp = requests.get(url, headers=HEADERS, timeout=15)
                resp.raise_for_status()
                # Parse with BeautifulSoup (pd.read_html would need lxml)
                soup = BeautifulSoup(resp.text, "html.parser")
                for table in soup.find_all("table"):
                    rows = table.find_all("tr")
                    if len(rows) < 50:
                        continue
                    header = [c.get_text(strip=True).lower() for c in rows[0].find_all(["th", "td"])]
                    if "symbol" not in header:
                        continue
                    sym_idx = header.index("symbol")
                    for row in rows[1:]:
                        cells = row.find_all(["td", "th"])
                        if len(cells) > sym_idx:
                            sym = cells[sym_idx].get_text(strip=True).replace(".", "-")
                            if sym:
                                tickers.append(sym)
                    break
            except Exception as e:
                logger.warning(f"  S&P mid/small list fetch failed ({url}): {e}")
        new_tickers = sorted({t for t in tickers if t and t.lower() != "nan"} - set(rs_universe))
        if not new_tickers:
            return rs_universe
        logger.info(f"  Downloading {len(new_tickers)} S&P 400/600 stocks (7mo) to broaden RS universe...")
        data = yf.download(new_tickers, period="7mo", interval="1d", auto_adjust=True, progress=False)
        closes = data["Close"]
        valid = closes.dropna(thresh=int(len(closes) * 0.5), axis=1)
        if valid.empty:
            return rs_universe
        base = valid.iloc[max(0, len(valid) - 127)]
        perf = ((valid.iloc[-1] - base) / base * 100).dropna()
        merged = {**perf.to_dict(), **rs_universe}
        logger.info(f"  RS universe broadened: {len(rs_universe)} S&P 500 + {len(merged) - len(rs_universe)} mid/small = {len(merged)}")
        return merged
    except Exception as e:
        logger.warning(f"  S&P mid/small RS extension failed: {e}")
        return rs_universe


MIN_BREADTH_UNIVERSE = 3000   # NASDAQ + NYSE hold ~5,300 stocks / ADRs


def _breadth_from_rows(df) -> tuple[dict | None, dict | None, dict | None, dict | None]:
    """Pure (tested).  One row per stock: close, change, high, low, SMA50, SMA200, price_52_week_high, price_52_week_low.
    Returns (adv_dec, new_hl, sma50_counts, sma200_counts) in the shape the dashboard reads."""
    import pandas as pd

    total = len(df)
    if not total:
        return None, None, None, None
    n = df[["close", "change", "high", "low", "SMA50", "SMA200", "price_52_week_high", "price_52_week_low"]].apply(pd.to_numeric, errors="coerce")

    def _pct(part: int, whole: int) -> float | None:
        return round(part / whole * 100, 1) if whole else None

    adv, dec = int((n["change"] > 0).sum()), int((n["change"] < 0).sum())
    adv_dec = {"advancing": adv, "declining": dec, "total": total, "adv_pct": _pct(adv, total), "dec_pct": _pct(dec, total)}

    # TradingView's 52-week high / low include today, so "today touched it" = a new high / low today.
    nh, nlo = int((n["high"] >= n["price_52_week_high"]).sum()), int((n["low"] <= n["price_52_week_low"]).sum())
    new_hl = {"new_high": nh, "new_low": nlo, "total": nh + nlo, "nh_pct": _pct(nh, nh + nlo), "nl_pct": _pct(nlo, nh + nlo)}

    def _vs_sma(column: str) -> dict | None:
        have = n[n["close"].notna() & n[column].notna()]          # recent listings have no 200-day average yet: not counted either way
        count = len(have)
        if not count:
            return None
        above = int((have["close"] > have[column]).sum())
        return {"above": above, "below": count - above, "total": count, "above_pct": _pct(above, count), "below_pct": _pct(count - above, count)}

    return adv_dec, new_hl, _vs_sma("SMA50"), _vs_sma("SMA200")


def _fetch_market_breadth() -> tuple[dict | None, dict | None, dict | None, dict | None]:
    """Full-market Adv/Dec, NH/NL, above-SMA50 and above-SMA200 counts: every NASDAQ + NYSE common stock and ADR (no preferreds, funds or OTC),
    one TradingView screener call.  Replaced the Finviz screener counts 2026-11-29: Finviz's new site read only the LAST exchange of
    "exch_nasd,exch_nyse", so from 2026-10-18 every figure silently covered NYSE only."""
    try:
        from tradingview_screener import Query, col as tv_col  # type: ignore

        q = (Query().set_markets("america")
             .select("name", "close", "change", "high", "low", "SMA50", "SMA200", "price_52_week_high", "price_52_week_low")
             .where(tv_col("type").isin(["stock", "dr"]), tv_col("typespecs").has_none_of(["preferred"]),
                    tv_col("exchange").isin(["NASDAQ", "NYSE"]))
             .limit(10000))
        q.query.pop("filter2", None)
        matched, df = q.get_scanner_data()
        # A partial answer must not pass as "the market": ~5,000+ stocks are expected and the page must hold every match.
        if len(df) < MIN_BREADTH_UNIVERSE or len(df) < matched:
            logger.warning(f"  Market breadth skipped: got {len(df)} of {matched} stocks")
            return None, None, None, None
        adv_dec, new_hl, sma50_counts, sma200_counts = _breadth_from_rows(df)
        logger.info(f"  Market breadth: Adv/Dec={adv_dec['advancing']}/{adv_dec['declining']} | NH/NL={new_hl['new_high']}/{new_hl['new_low']} "
                    f"| SMA50 above={sma50_counts and sma50_counts['above_pct']}% | SMA200 above={sma200_counts and sma200_counts['above_pct']}% | total={len(df)}")
        return adv_dec, new_hl, sma50_counts, sma200_counts
    except Exception as e:
        logger.warning(f"  Market breadth failed: {e}")
        return None, None, None, None


def _fetch_nasdaq100_breadth() -> float | None:
    """Compute % of Nasdaq 100 stocks above their 50-day SMA."""
    try:
        import pandas as pd
        import yfinance as yf
        from io import StringIO
        resp = requests.get(
            "https://en.wikipedia.org/wiki/Nasdaq-100",
            headers=HEADERS, timeout=15
        )
        resp.raise_for_status()
        tables = pd.read_html(StringIO(resp.text))
        # Find the table with a 'Ticker' or 'Symbol' column
        tickers = None
        for t in tables:
            cols = [str(c).lower() for c in t.columns]
            if "ticker" in cols:
                tickers = t[t.columns[[i for i, c in enumerate(cols) if c == "ticker"][0]]].tolist()
                break
            if "symbol" in cols:
                tickers = t[t.columns[[i for i, c in enumerate(cols) if c == "symbol"][0]]].tolist()
                break
        if not tickers:
            return None
        tickers = [str(t).replace(".", "-") for t in tickers if str(t) not in ("nan", "")]
        logger.info(f"  Downloading {len(tickers)} Nasdaq-100 stocks for breadth...")
        data = yf.download(tickers, period="3mo", interval="1d", auto_adjust=True, progress=False)
        closes = data["Close"]
        valid = closes.dropna(thresh=int(len(closes) * 0.5), axis=1)
        above_50 = 0
        total = 0
        for col in valid.columns:
            col_data = valid[col].dropna()
            if len(col_data) >= 50:
                total += 1
                if float(col_data.iloc[-1]) > float(col_data.iloc[-50:].mean()):
                    above_50 += 1
        breadth = round(above_50 / total * 100, 1) if total > 0 else None
        logger.info(f"  Nasdaq-100 breadth (% above SMA50): {breadth}%")
        return breadth
    except Exception as e:
        logger.warning(f"  Nasdaq-100 breadth failed: {e}")
        return None


# ──────────────────────────────────────────────────────────────
# Scoring
# ──────────────────────────────────────────────────────────────

def _avg(stocks, key):
    vals = [s.get(key) for s in stocks if s.get(key) is not None]
    return sum(vals) / len(vals) if vals else 0


def _composite(stocks):
    return (_avg(stocks, "perf_1w") * 0.20 + _avg(stocks, "perf_1m") * 0.30
            + _avg(stocks, "perf_3m") * 0.30 + _avg(stocks, "perf_6m") * 0.20)


def _stock_score(s):
    """Composite momentum score. Normalises weight to available periods so
    recent IPOs (missing perf_3m / perf_6m) still compete on equal footing."""
    v, w_total = 0.0, 0.0
    for k, w in [("perf_1w", 0.2), ("perf_1m", 0.3), ("perf_3m", 0.3), ("perf_6m", 0.2)]:
        if s.get(k) is not None:
            v += s[k] * w
            w_total += w
    return v / w_total if w_total > 0 else 0.0


def _pick_tradeable_first(stocks: list[dict], n: int) -> list[dict]:
    """Pick top-n by momentum score, preferring stocks with avg dollar volume
    ≥ PREF_MIN_AVG_DOLLAR_VOL. Backfills from illiquid names only when fewer
    than n liquid candidates exist, so sub-themes never come back empty."""
    def _liquid(s):
        price, avg_vol = s.get("price") or 0, s.get("avg_volume") or 0
        return price * avg_vol >= PREF_MIN_AVG_DOLLAR_VOL
    liquid   = sorted([s for s in stocks if _liquid(s)],     key=_stock_score, reverse=True)
    illiquid = sorted([s for s in stocks if not _liquid(s)], key=_stock_score, reverse=True)
    return (liquid + illiquid)[:n]


def _composite_ind(ind: dict) -> float:
    """Composite score for a single industry dict (from groups page)."""
    return ((ind.get("perf_1w") or 0) * 0.20 + (ind.get("perf_1m") or 0) * 0.30
            + (ind.get("perf_3m") or 0) * 0.30 + (ind.get("perf_6m") or 0) * 0.20)


def _add_rotation_ranks(rankings: list[dict]) -> None:
    """Annotate theme/industry ranking dicts in-place with rotation signals.

    rank_1w / rank_3m — position when ranked by that window's perf (1 = best)
    rotation_delta    — rank_3m − rank_1w; positive = short-term rank has
                        jumped ahead of long-term rank (early rotation in)
    accelerating      — True when the jump spans ≥25% of the universe
                        (min 3 places) AND 1W perf is positive
    """
    n = len(rankings)
    if n < 2:
        return
    by_1w = sorted(rankings, key=lambda t: t.get("perf_1w") or 0, reverse=True)
    by_3m = sorted(rankings, key=lambda t: t.get("perf_3m") or 0, reverse=True)
    rank_1w = {id(t): i + 1 for i, t in enumerate(by_1w)}
    rank_3m = {id(t): i + 1 for i, t in enumerate(by_3m)}
    threshold = max(3, round(n * 0.25))
    for t in rankings:
        t["rank_1w"] = rank_1w[id(t)]
        t["rank_3m"] = rank_3m[id(t)]
        t["rotation_delta"] = t["rank_3m"] - t["rank_1w"]
        t["accelerating"] = (t["rotation_delta"] >= threshold
                             and (t.get("perf_1w") or 0) > 0)


# ──────────────────────────────────────────────────────────────
# TradingView enrichment for thematic stocks
# ──────────────────────────────────────────────────────────────

def _tv_enrich_thematic_stocks(stocks: list[dict]) -> None:
    """
    Enrich thematic stock dicts in-place using TradingView screener as the
    authoritative source for:

      company        — TradingView 'description' (full legal name).
      dollar_volume  — TradingView average_volume_10d_calc × close.
      perf_1d/1w/1m/3m/6m — TradingView rolling Perf.* fields, identical to
                       what screener_builder.py uses.  Overrides the yfinance
                       trading-day-window values set by _rolling_perf_from_closes().
      perf_1y/perf_ytd — TradingView Perf.Y / Perf.YTD.  perf_ytd is set here, AFTER
                       get_thematic_stocks() pops it from the Finviz detail dict, so the
                       frontend's YTD period toggle has a value for every US thematic stock.

    Foreign tickers (contain '.') are skipped — Finviz/yfinance values kept.
    All tickers resolved in a single batched screener call (≤1 500 per batch).
    """
    us_tickers = list({s["ticker"] for s in stocks if "." not in s.get("ticker", "")})
    if not us_tickers:
        return

    try:
        from tradingview_screener import Query, col as tv_col  # type: ignore
    except ImportError:
        logger.warning("tradingview_screener not available; skipping TV enrichment for thematic stocks")
        return

    company_map:  dict[str, str]  = {}
    dvol_map:     dict[str, int]  = {}
    tv_perf_map:  dict[str, dict] = {}

    batch_size = 1500
    for i in range(0, len(us_tickers), batch_size):
        chunk = us_tickers[i : i + batch_size]
        try:
            _, df = (
                Query()
                .select(
                    "name", "description", "close", "average_volume_10d_calc",
                    "change",     # 1D rolling %
                    "Perf.W",     # 1W rolling %
                    "Perf.1M",    # 1M rolling %
                    "Perf.3M",    # 3M rolling %
                    "Perf.6M",    # 6M rolling %
                    "Perf.Y",     # 1Y rolling %
                    "Perf.YTD",   # calendar year-to-date %
                )
                .where(tv_col("name").isin(chunk))
                .limit(len(chunk) + 50)
                .get_scanner_data()
            )
            for _, row in df.iterrows():
                tkr  = str(row["name"])
                desc = str(row.get("description", "")).strip()
                if desc:
                    company_map[tkr] = desc
                try:
                    tv_close   = float(row["close"])
                    tv_avg_vol = float(row["average_volume_10d_calc"])
                    if tv_close > 0 and tv_avg_vol > 0:
                        dvol_map[tkr] = round(tv_close * tv_avg_vol)
                except (TypeError, ValueError, KeyError):
                    pass
                perf = {}
                for tv_field, out_key in [
                    ("change",  "perf_1d"),
                    ("Perf.W",  "perf_1w"),
                    ("Perf.1M", "perf_1m"),
                    ("Perf.3M", "perf_3m"),
                    ("Perf.6M", "perf_6m"),
                    ("Perf.Y",  "perf_1y"),
                    ("Perf.YTD", "perf_ytd"),
                ]:
                    try:
                        v = row.get(tv_field)
                        if v is not None:
                            perf[out_key] = round(float(v), 2)
                    except (TypeError, ValueError):
                        pass
                if perf:
                    tv_perf_map[tkr] = perf
        except Exception as exc:
            logger.warning(f"TV thematic enrichment batch {i} failed: {exc}")

    logger.info(
        f"  TV thematic enrichment: {len(company_map)} names, "
        f"{len(dvol_map)} $Vol, {len(tv_perf_map)} perf sets / {len(us_tickers)} unique US tickers"
    )

    for s in stocks:
        tkr = s.get("ticker", "")
        if tkr in company_map:
            s["company"] = company_map[tkr]
        if tkr in dvol_map:
            s["dollar_volume"]     = dvol_map[tkr]
            s["avg_dollar_volume"] = dvol_map[tkr]
        if tkr in tv_perf_map:
            s.update(tv_perf_map[tkr])


# ──────────────────────────────────────────────────────────────
# Build pipeline
# ──────────────────────────────────────────────────────────────

def build_data() -> dict:
    logger.info("=" * 60)
    logger.info("Thematic Scanner v5 — Industry → Parent Theme → Stocks")
    if not is_trading_day():
        logger.info(f"⚠ Non-trading day — using last session ({last_trading_date().isoformat()})")
    logger.info("=" * 60)

    # ── Step 0: Fetch Finviz themes map (40 parent themes, 5 timeframes) ──
    logger.info("Step 0: Fetching Finviz themes map performance...")
    finviz_theme_rankings = fetch_themes_map_performance()
    _add_rotation_ranks(finviz_theme_rankings)
    for t in finviz_theme_rankings[:10]:
        badge = " ★ Stage2" if t["stage2_momentum"] else ""
        logger.info(f"  {t['name']:35} RS={t['rs_score']:+7.2f}  1D={t['perf_1d']:+.2f}%  1W={t['perf_1w']:+.2f}%  1M={t['perf_1m']:+.2f}%  3M={t['perf_3m']:+.2f}%  6M={t['perf_6m']:+.2f}%{badge}")

    # ── Step 1: Fetch all industry performance (single request) ──
    logger.info("Step 1: Fetching industry performance from Finviz groups...")
    industries = fetch_industry_performance()
    if not industries:
        logger.error("  Failed to fetch industry performance!")
        industries = []
    _sleep()

    # ── Step 1b: Discover industry filter codes for stock fetching ──
    logger.info("Step 1b: Discovering industry filter codes...")
    ind_codes = discover_industry_codes([i["name"] for i in industries])
    _sleep()

    # ── Step 2: Aggregate into parent themes ──
    logger.info("Step 2: Aggregating into parent themes...")
    theme_rankings = aggregate_theme_performance(industries)
    for t in theme_rankings:
        badge = " ★ Stage2" if t["stage2_momentum"] else ""
        logger.info(f"  {t['name']:30} RS={t['rs_score']:+7.2f}  1D={t['perf_1d']:+.1f}%  1W={t['perf_1w']:+.1f}%  1M={t['perf_1m']:+.1f}%  3M={t['perf_3m']:+.1f}%  6M={t['perf_6m']:+.1f}%{badge}")

    # ── Step 2b: Inject hardcoded themes (e.g., Quantum Computing not in Finviz) ──
    logger.info("Step 2b: Injecting hardcoded themes...")
    for hname, htickers in HARDCODED_THEMES.items():
        entry = _build_hardcoded_theme_entry(hname, htickers)
        if entry:
            theme_rankings.append(entry)
    theme_rankings.sort(key=lambda t: t["rs_score"], reverse=True)
    _add_rotation_ranks(theme_rankings)
    for t in theme_rankings:
        if t.get("accelerating"):
            logger.info(f"  ⚡ Rotation: {t['name']} 1W rank #{t['rank_1w']} vs 3M rank #{t['rank_3m']} (+{t['rotation_delta']})")

    # ── Step 3: For top themes, drill into industries → stocks ──
    top_themes = theme_rankings[:TOP_THEMES]
    logger.info(f"\nStep 3: Drilling into top {len(top_themes)} themes for stock details...")
    all_detail_cache: dict[str, dict | None] = {}
    output_themes = []

    for theme in top_themes:
        theme_name = theme["name"]
        logger.info(f"\n{'─'*50}")
        logger.info(f"Theme: {theme_name} ({theme['n_industries']} industries)")

        # Hardcoded themes: fetch stock details directly from ticker list
        if theme.get("_hardcoded"):
            picks = [{"ticker": t} for t in theme["_tickers"]]
            sub_stocks = _fetch_details(picks, all_detail_cache)
            if sub_stocks:
                output_themes.append({
                    "name": theme_name,
                    "subthemes": [{"name": theme_name, "stocks": sub_stocks}],
                })
            continue

        # Sort industries within this theme by their composite perf
        theme_industries = [i for i in industries if i["parent_theme"] == theme_name]
        theme_industries.sort(key=lambda i: _composite_ind(i), reverse=True)
        top_industries = theme_industries[:TOP_SUBTHEMES_PER_THEME]

        theme_subthemes = []
        for ind in top_industries:
            ind_name = ind["name"]
            ind_code = ind_codes.get(ind_name)
            if not ind_code:
                logger.warning(f"  No filter code for industry: {ind_name}")
                continue

            logger.info(f"  Industry: {ind_name} (code={ind_code})")
            stocks = fetch_screener_stocks("ind", ind_code)
            if not stocks:
                continue
            picks = _pick_tradeable_first(stocks, TOP_STOCKS_PER_SUBTHEME)
            sub_stocks = _fetch_details(picks, all_detail_cache)
            if sub_stocks:
                # Tradeable-first ordering: ADR ≥5% + $300M names float to the top
                sub_stocks.sort(
                    key=lambda s: (
                        (s.get("adr_pct") or 0) >= PREF_MIN_ADR_PCT
                        and (s.get("avg_dollar_volume") or s.get("dollar_volume") or 0) >= PREF_MIN_AVG_DOLLAR_VOL,
                        _stock_score(s),
                    ),
                    reverse=True,
                )
                theme_subthemes.append({"name": ind_name, "stocks": sub_stocks})

        if theme_subthemes:
            output_themes.append({"name": theme_name, "subthemes": theme_subthemes})

    # ── Step 3b: Fetch stocks for remaining heatmap themes (top5 + bottom5 by 1D) ──
    # Map finviz map theme names that don't exist in theme_rankings to industry names
    _HEATMAP_FALLBACK_INDUSTRIES: dict[str, list[str]] = {
        "Education Technology":        ["Education & Training Services"],
        "Social Media":                ["Internet Content & Information"],
        "Biometrics":                  ["Security & Protection Services"],
        "Nanotechnology":              ["Specialty Chemicals"],
        "Crypto & Blockchain":         ["Financial Data & Stock Exchanges", "Capital Markets"],
        "Virtual & Augmented Reality": ["Electronic Gaming & Multimedia", "Computer Hardware"],
        "Wearables":                   ["Consumer Electronics"],
        "Smart Home":                  ["Consumer Electronics", "Specialty Industrial Machinery"],
        "Aging Population & Longevity":["Biotechnology", "Medical Devices"],
        "Healthy Food & Nutrition":    ["Packaged Foods", "Farm Products"],
        "Agriculture & FoodTech":      ["Agricultural Inputs", "Farm Products"],
        # Previously missing — no theme_rankings entry
        "Autonomous Systems":          ["Auto Manufacturers", "Electronic Components"],
        "Big Data":                    ["Software - Infrastructure", "Information Technology Services"],
        "Commodities Agriculture":     ["Agricultural Inputs", "Farm Products"],
        "Commodities Energy":          ["Oil & Gas E&P", "Oil & Gas Midstream"],
        "Internet of Things":          ["Electronic Components", "Scientific & Technical Instruments"],
        "Robotics":                    ["Farm & Heavy Construction Machinery", "Scientific & Technical Instruments"],
        "Space Tech":                  ["Aerospace & Defense"],
        # Fallback for themes that ARE in theme_rankings but occasionally skip
        "E-Commerce":                  ["Internet Retail"],
        "Fintech":                     ["Financial Data & Stock Exchanges", "Software - Application"],
    }

    # Build theme_name → industries lookup from theme_rankings
    _tr_industries = {t["name"]: t.get("industries", []) for t in theme_rankings}

    output_theme_names = {t["name"] for t in output_themes}
    # Fetch stocks for ALL remaining themes so every heatmap card is clickable
    heatmap_extra_names = [t["name"] for t in finviz_theme_rankings
                           if t["name"] not in output_theme_names]

    logger.info(f"\nStep 3b: Fetching stocks for {len(heatmap_extra_names)} remaining heatmap themes...")
    heatmap_themes: list[dict] = []
    for theme_name in heatmap_extra_names:
        # Prefer industry codes from theme_rankings, fall back to HEATMAP_FALLBACK_INDUSTRIES
        ind_names = _tr_industries.get(theme_name) or _HEATMAP_FALLBACK_INDUSTRIES.get(theme_name, [])
        if not ind_names:
            logger.warning(f"  No industry mapping for heatmap theme: {theme_name}")
            continue

        logger.info(f"  Fetching: {theme_name} via industries: {ind_names}")
        theme_subthemes = []
        for ind_name in ind_names[:TOP_SUBTHEMES_PER_THEME]:
            ind_code = ind_codes.get(ind_name)
            if not ind_code:
                logger.warning(f"    No filter code for: {ind_name}")
                continue
            stocks = fetch_screener_stocks("ind", ind_code, max_pages=3)
            if not stocks:
                continue
            picks = _pick_tradeable_first(stocks, TOP_STOCKS_PER_SUBTHEME)
            sub_stocks = _fetch_details(picks, all_detail_cache)
            if sub_stocks:
                # Tradeable-first ordering: ADR ≥5% + $300M names float to the top
                sub_stocks.sort(
                    key=lambda s: (
                        (s.get("adr_pct") or 0) >= PREF_MIN_ADR_PCT
                        and (s.get("avg_dollar_volume") or s.get("dollar_volume") or 0) >= PREF_MIN_AVG_DOLLAR_VOL,
                        _stock_score(s),
                    ),
                    reverse=True,
                )
                theme_subthemes.append({"name": ind_name, "stocks": sub_stocks})
            _sleep()

        if theme_subthemes:
            heatmap_themes.append({"name": theme_name, "subthemes": theme_subthemes})

    # ── Step 3c: Full detail for hardcoded themes not already in top 5 ──
    # Hardcoded themes (Neocloud, Quantum Computing) aren't Finviz map themes, so
    # Step 3b never picks them up. Without this, whenever they're NOT in the top 5
    # they only carry the theme_rankings summary stats (no per-stock company name,
    # market cap, sector, ADR% etc.) — the frontend then has to backfill from the
    # 500-name screener universe, which misses smaller/newer tickers entirely.
    hardcoded_extra = [name for name in HARDCODED_THEMES if name not in output_theme_names]
    if hardcoded_extra:
        logger.info(f"\nStep 3c: Fetching full detail for {len(hardcoded_extra)} hardcoded theme(s) not in top 5...")
        for theme_name in hardcoded_extra:
            tickers = HARDCODED_THEMES[theme_name]
            picks = [{"ticker": t} for t in tickers]
            sub_stocks = _fetch_details(picks, all_detail_cache)
            if sub_stocks:
                heatmap_themes.append({"name": theme_name, "subthemes": [{"name": theme_name, "stocks": sub_stocks}]})
                logger.info(f"  {theme_name}: {len(sub_stocks)}/{len(tickers)} tickers enriched")

    # ── Step 4: Mark pure_play (appears in only one subtheme across all themes) ──
    ticker_count: dict[str, int] = {}
    for th in output_themes:
        for sub in th.get("subthemes", []):
            for stock in sub["stocks"]:
                ticker_count[stock["ticker"]] = ticker_count.get(stock["ticker"], 0) + 1
    for th in output_themes:
        for sub in th.get("subthemes", []):
            for stock in sub["stocks"]:
                stock["pure_play"] = ticker_count.get(stock["ticker"], 1) == 1

    # ── Step 5: Compute RS vs S&P 500 universe + breadth ──
    logger.info("\nStep 5: Building RS universe from S&P 500...")
    rs_universe, sp500_breadth, sp500_breadth_200, sp500_prices = _build_sp500_rs_universe()
    logger.info(f"  RS universe: {len(rs_universe)} stocks | S&P 500 breadth 50D: {sp500_breadth}% | 200D: {sp500_breadth_200}%")

    # Build market internals now — reuse the breadth values already computed above
    # so market_internals.py doesn't re-download the entire S&P 500 universe.
    logger.info("  Building market internals (VIX, TICK, Trading Index, T2108, 10Y yield)...")
    try:
        from market_internals import build_internals
        market_internals_data = build_internals(s5fi=sp500_breadth, mmth=sp500_breadth_200)
    except Exception as _mi_err:
        logger.warning(f"  market_internals failed (non-fatal): {_mi_err}")
        market_internals_data = None

    logger.info("  Fetching full-market breadth from TradingView...")
    market_adv_dec, market_new_hl, market_sma50, market_sma200 = _fetch_market_breadth()

    all_stocks_flat = []
    for th in output_themes + heatmap_themes:
        for sub in th.get("subthemes", []):
            all_stocks_flat.extend(sub["stocks"])

    if rs_universe:
        rs_universe = _extend_rs_universe_midsmall(rs_universe)

    if rs_universe and all_stocks_flat:
        # Include the scanned stocks themselves so high-ADR thematic names are
        # ranked against their own cohort, not just index constituents.
        rank_universe = dict(rs_universe)
        for stock in all_stocks_flat:
            tkr = stock.get("ticker")
            perf = stock.get("perf_6m") or stock.get("perf_3m")
            if tkr and perf is not None and tkr not in rank_universe:
                rank_universe[tkr] = perf
        sorted_perfs = sorted(rank_universe.values())
        n = len(sorted_perfs)
        for stock in all_stocks_flat:
            perf = stock.get("perf_6m") or stock.get("perf_3m") or 0
            rank = sum(1 for v in sorted_perfs if v <= perf)
            stock["rs_52w"] = max(1, min(99, int((rank / max(n, 1)) * 98) + 1))
    elif all_stocks_flat:
        # Fallback: internal ranking if S&P 500 fetch failed
        perfs = [(i, s.get("perf_6m") or s.get("perf_3m") or 0) for i, s in enumerate(all_stocks_flat)]
        perfs.sort(key=lambda x: x[1])
        n = len(perfs)
        for rank, (idx, _) in enumerate(perfs):
            all_stocks_flat[idx]["rs_52w"] = max(1, min(99, int((rank / max(n - 1, 1)) * 98) + 1))

    # Re-sort with RS now available — but keep tradeable-first (ADR ≥5% +
    # $300M $Vol) as the primary key so the step-3 ordering isn't clobbered.
    for th in output_themes + heatmap_themes:
        for sub in th.get("subthemes", []):
            sub["stocks"].sort(
                key=lambda s: (
                    (s.get("adr_pct") or 0) >= PREF_MIN_ADR_PCT
                    and (s.get("avg_dollar_volume") or s.get("dollar_volume") or 0) >= PREF_MIN_AVG_DOLLAR_VOL,
                    s.get("rs_52w", 0),
                ),
                reverse=True,
            )

    # ── Step 5b: Enrich thematic stocks with TradingView company names + $Vol + rolling perfs ──
    logger.info("\nStep 5b: Enriching thematic stocks from TradingView (company names + $Vol + rolling perfs)...")
    _tv_enrich_thematic_stocks(all_stocks_flat)

    # ── Step 6: Fetch SPY benchmark + market condition ──
    logger.info("\nStep 6: Fetching SPY & QQQ market condition...")
    _sleep()
    spy_detail = fetch_stock_detail("SPY")
    spy_benchmarks = {}
    if spy_detail:
        for k in ["perf_1w", "perf_1m", "perf_3m", "perf_6m"]:
            spy_benchmarks[k] = spy_detail.get(k)

    # Fetch Nasdaq-100 breadth for QQQ (S&P 500 reused as proxy for SPY and IWM)
    qqq_breadth = _fetch_nasdaq100_breadth()
    _sleep()

    spy_ind = fetch_market_indicators("SPY", breadth=sp500_breadth)
    _sleep()
    qqq_ind = fetch_market_indicators("QQQ", breadth=qqq_breadth)
    _sleep()
    iwm_ind = fetch_market_indicators("IWM", breadth=sp500_breadth)  # S&P 500 as proxy
    _sleep()
    cash_indices = fetch_cash_indices()
    _sleep()
    macro_assets = fetch_macro_assets()
    signal = _market_signal(spy_ind, qqq_ind) if spy_ind and qqq_ind else "yellow"
    market_condition = {
        "signal": signal,
        "spy": spy_ind,
        "qqq": qqq_ind,
        "iwm": iwm_ind,
        **cash_indices,
        "breadth_50d": sp500_breadth,
        "breadth_200d": sp500_breadth_200,
        "adv_dec": market_adv_dec,
        "new_hl": market_new_hl,
        "sma50_counts": market_sma50,
        "sma200_counts": market_sma200,
        **macro_assets,
    }
    logger.info(
        f"  Market signal: {signal} | "
        f"SPY sma50={spy_ind.get('sma50_pct')} status={spy_ind.get('index_status')} breadth={sp500_breadth}% | "
        f"QQQ sma50={qqq_ind.get('sma50_pct')} status={qqq_ind.get('index_status')} breadth={qqq_breadth}%"
    )

    # Fetch VIX from TradingView scanner API
    vix_value = None
    try:
        vix_resp = requests.post(
            "https://scanner.tradingview.com/global/scan",
            json={"symbols": {"tickers": ["CBOE:VIX"]}, "columns": ["close"]},
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
        vix_resp.raise_for_status()
        rows = vix_resp.json().get("data", [])
        if rows and rows[0].get("d"):
            vix_value = round(float(rows[0]["d"][0]), 2)
            logger.info(f"  VIX (TradingView): {vix_value}")
    except Exception as e:
        logger.warning(f"  VIX TradingView fetch failed: {e}")

    # Data date = the ET trading session this scrape represents. Basing it on the
    # America/New_York date (not UTC) is immune to the run finishing after midnight
    # UTC — the reason the old code used last_trading_date(), which overcorrected and
    # stamped the data one session behind (e.g. Monday's close labelled Friday).
    et_today = datetime.now(ZoneInfo("America/New_York")).date()
    updated = et_today if is_trading_day(et_today) else last_trading_date(et_today)

    # Build industry_rankings (raw per-industry data with parent_theme tag)
    industry_rankings = [
        {k: v for k, v in ind.items() if k != "perf_1y"}
        for ind in industries
        if ind.get("parent_theme") != "Other"
    ]
    _add_rotation_ranks(industry_rankings)

    # % Intraday for theme_rankings / finviz_theme_rankings: average each drilled-into
    # theme's own individually-scraped stocks (grouped structurally by output_themes,
    # not by industry-name matching — the scanned stocks' "industry" field comes from
    # TradingView in CI and doesn't line up with Finviz's industry_rankings taxonomy,
    # so only the theme-level rollup is reliable). Only covers the top drilled-into
    # themes; the rest stay None and render as "—" in the Leaderboard.
    _theme_intraday = {}
    for _theme in output_themes:
        _vals = [
            s.get("perf_intraday")
            for st in _theme.get("subthemes", [])
            for s in st.get("stocks", [])
            if s.get("perf_intraday") is not None
        ]
        if _vals:
            _theme_intraday[_theme["name"].lower()] = round(sum(_vals) / len(_vals), 2)
    for _rankings in (theme_rankings, finviz_theme_rankings):
        for _r in _rankings:
            _r["perf_intraday"] = _theme_intraday.get((_r.get("name") or "").lower())

    # fine_theme — tag every theme/output-theme with its Theme Leaderboard
    # bucket so the frontend can cross-reference "which of our drilled themes
    # corresponds to Theme Leaderboard's #1 fine_theme" without its own
    # name-matching table. theme_rankings' ~30 names already line up almost
    # 1:1 with fine_theme's 29 buckets (see THEME_TO_FINE_THEME_OVERRIDES);
    # finviz_theme_rankings uses a different, more granular ~40-name Finviz
    # taxonomy that doesn't line up the same way, so it's left untagged here
    # — it's being retired as a ranking/display source in favor of the
    # Category-Leaderboard-derived fine_theme_rankings.
    for _r in theme_rankings:
        _r["fine_theme"] = to_fine_theme(_r.get("name") or "")
    for _theme in output_themes:
        _theme["fine_theme"] = to_fine_theme(_theme["name"])

    logger.info("Fetching macro news...")
    macro_news = fetch_macro_news()

    # Convert TICKER_EXTRA_SUBTHEMES tuples to JSON-serialisable dicts
    ticker_extra_subthemes = {
        t: [{"theme": th, "subtheme": sub} for th, sub in pairs]
        for t, pairs in TICKER_EXTRA_SUBTHEMES.items()
    }

    generated_at = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET")

    return {
        "last_updated": updated.isoformat(),
        "generated_at": generated_at,
        "themes": output_themes,
        "heatmap_themes": heatmap_themes,
        "theme_rankings": theme_rankings,
        "industry_rankings": industry_rankings,
        "finviz_theme_rankings": finviz_theme_rankings,
        "spy_benchmarks": spy_benchmarks,
        "market_condition": market_condition,
        "vix": vix_value,
        "macro_news": macro_news,
        "ticker_extra_subthemes": ticker_extra_subthemes,
        "market_internals": market_internals_data,
        "_sp500_prices": sp500_prices,
    }


def fetch_earnings_yf(ticker: str) -> str | None:
    """Return next earnings date as 'MMM DD' string using yfinance, or None."""
    try:
        import yfinance as yf
        from datetime import date as _date
        cal = yf.Ticker(ticker).calendar
        if not cal:
            return None
        dates = cal.get("Earnings Date")
        if not dates:
            return None
        # calendar returns a list of timestamps
        if not isinstance(dates, list):
            dates = [dates]
        today = _date.today()
        upcoming = []
        for d in dates:
            # yfinance returns datetime.date or Timestamp
            d_date = d.date() if hasattr(d, "date") and callable(d.date) else d
            if d_date >= today:
                upcoming.append(d_date)
        if not upcoming:
            return None
        return upcoming[0].strftime("%b %-d")
    except Exception:
        return None


def _tv_batch_detail(tickers: list[str]) -> dict[str, dict]:
    """Batch per-stock detail from the TradingView screener — the CI-safe
    replacement for per-stock Finviz quote scraping. Finviz rate-limits the
    GitHub Actions runner IP, which silently dropped most stocks and left the
    themes severely under-populated. TradingView (already used for the breadth
    screener) returns everything we need in one batched query and isn't blocked.

    Returns {ticker: detail}. Foreign tickers (contain '.') are skipped so the
    Finviz fallback in _fetch_details can handle them.
    """
    import math
    us = list({t for t in tickers if t and "." not in t})
    if not us:
        return {}
    try:
        from tradingview_screener import Query, col as tv_col  # type: ignore
    except ImportError:
        logger.warning("tradingview_screener unavailable — using Finviz per-stock fallback")
        return {}

    def _f(v, nd=2):
        try:
            f = float(v)
            return round(f, nd) if math.isfinite(f) else None
        except (TypeError, ValueError):
            return None

    def _pct(close, sma):
        s = _f(sma)
        return round((close / s - 1) * 100, 2) if s and s > 0 else None

    FIELDS = ["name", "description", "close", "change", "open",
              "Perf.W", "Perf.1M", "Perf.3M", "Perf.6M", "Perf.Y",
              "average_volume_10d_calc", "volume", "market_cap_basic",
              "price_52_week_high", "price_52_week_low", "ATR", "relative_volume_10d_calc",
              "SMA10", "SMA20", "SMA50", "SMA200", "sector", "industry"]
    out: dict[str, dict] = {}
    for i in range(0, len(us), 1000):
        chunk = us[i:i + 1000]
        try:
            _, df = (Query().select(*FIELDS)
                     .where(tv_col("name").isin(chunk))
                     .limit(len(chunk) + 50).get_scanner_data())
        except Exception as exc:
            logger.warning(f"TV detail batch {i} failed: {exc}")
            continue
        for _, row in df.iterrows():
            try:
                tkr = str(row["name"])
                close = float(row["close"])
            except (TypeError, ValueError, KeyError):
                continue
            if not (close > 0):
                continue
            avg_vol = _f(row.get("average_volume_10d_calc"), 0) or 0
            atr  = _f(row.get("ATR"))
            hi52 = _f(row.get("price_52_week_high"))
            mktcap = _f(row.get("market_cap_basic"), 0)
            open_px = _f(row.get("open"))
            out[tkr] = {
                "ticker": tkr,
                "company": str(row.get("description", "") or "").strip(),
                "price": round(close, 2),
                "perf_intraday": round((close / open_px - 1) * 100, 2) if open_px and open_px > 0 else None,
                "change_pct": _f(row.get("change")) or 0,
                "volume": int(_f(row.get("volume"), 0) or 0),
                "avg_volume": int(avg_vol),
                "dollar_volume":     round(close * avg_vol) if avg_vol else 0,
                "avg_dollar_volume": round(close * avg_vol) if avg_vol else 0,
                "adr_pct": round(atr / close * 100, 2) if atr else None,
                "mkt_cap_b": round(mktcap / 1e9, 2) if mktcap else None,
                "52w_high": hi52,
                "52w_low": _f(row.get("price_52_week_low")),
                "dist_52w_high": round((close / hi52 - 1) * 100, 2) if hi52 else None,
                "rvol": _f(row.get("relative_volume_10d_calc")),
                "sector": str(row.get("sector", "") or ""),
                "industry": str(row.get("industry", "") or ""),
                "perf_1d": _f(row.get("change")),
                "perf_1w": _f(row.get("Perf.W")),
                "perf_1m": _f(row.get("Perf.1M")),
                "perf_3m": _f(row.get("Perf.3M")),
                "perf_6m": _f(row.get("Perf.6M")),
                "perf_1y": _f(row.get("Perf.Y")),
                "sma10_pct":  _pct(close, row.get("SMA10")),
                "sma20_pct":  _pct(close, row.get("SMA20")),
                "sma50_pct":  _pct(close, row.get("SMA50")),
                "sma200_pct": _pct(close, row.get("SMA200")),
            }
    logger.info(f"  TV detail: resolved {len(out)}/{len(us)} US tickers")
    return out


def _fetch_details(picks: list[dict], cache: dict) -> list[dict]:
    result = []
    # Batch-fetch full detail from TradingView (CI-safe) for all uncached picks;
    # Finviz per-stock scraping is only a fallback for tickers TV can't resolve.
    need = [s["ticker"] for s in picks if s["ticker"] not in cache]
    tv_map = _tv_batch_detail(need) if need else {}
    for s in picks:
        t = s["ticker"]
        if t not in cache:
            detail = tv_map.get(t)
            from_finviz = False
            if not detail:
                logger.info(f"      {t} (finviz fallback)...")
                detail = fetch_stock_detail(t)
                from_finviz = True
            if detail:
                price_data = fetch_sparkline(t)
                detail["sparkline"] = price_data.get("sparkline", [])
                detail["bars_30d"] = price_data.get("bars_30d", [])
                detail["setup_label"] = _classify_setup(detail["bars_30d"], detail.get("rvol"))
                if detail.get("sma10_pct") is None:
                    detail["sma10_pct"] = price_data.get("sma10_pct")
                detail["earnings"] = fetch_earnings_yf(t)
                detail["short_pct"] = fetch_short_interest(t)
                # Finviz gives calendar-month perf → override with yfinance rolling.
                # TV already returns rolling perf, so only do this for the fallback.
                if from_finviz:
                    detail.update(_rolling_perf_from_closes(detail["sparkline"]))
            cache[t] = detail
            if from_finviz:
                _sleep()   # pace Finviz only; TV is batched
        d = cache.get(t)
        if d is None:
            continue
        stock = d.copy()
        stock["pure_play"] = False
        stock.pop("perf_ytd", None)
        result.append(stock)
    return result


MACRO_QUERIES = [
    "Federal Reserve interest rate",
    "FOMC Fed rate decision",
    "US jobs report nonfarm payroll",
    "US unemployment CPI inflation",
    "US GDP recession",
    "US China trade war tariff",
    "war conflict geopolitical",
    "US debt ceiling Treasury",
    "oil price OPEC",
]

MACRO_KEYWORDS = [
    "fed", "federal reserve", "fomc", "rate hike", "rate cut", "interest rate",
    "nonfarm", "payroll", "unemployment", "jobs report", "cpi", "ppi", "inflation",
    "gdp", "recession", "tariff", "trade war", "sanction",
    "war", "conflict", "invasion", "military", "nato",
    "debt ceiling", "shutdown", "opec", "oil price",
]

def fetch_macro_news() -> list[dict]:
    """Fetch high-impact macro news via Alpaca (if key available) or Google News RSS."""
    alpaca_key    = os.environ.get("ALPACA_API_KEY", "")
    alpaca_secret = os.environ.get("ALPACA_SECRET_KEY", "")

    if alpaca_key and alpaca_secret:
        return _fetch_alpaca_macro_news(alpaca_key, alpaca_secret)
    return _fetch_rss_macro_news()


def _fetch_alpaca_macro_news(api_key: str, secret: str) -> list[dict]:
    """Fetch macro news from Alpaca News API, filtered to high-impact stories."""
    from datetime import datetime, timezone, timedelta
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        url = "https://data.alpaca.markets/v1beta1/news"
        params = {
            "symbols": "SPY,QQQ,GLD,USO,TLT",
            "limit": 50,
            "start": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sort": "desc",
        }
        resp = requests.get(url, params=params,
                            headers={"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": secret},
                            timeout=15)
        resp.raise_for_status()
        articles = resp.json().get("news", [])
        results = []
        seen = set()
        for a in articles:
            title = a.get("headline", "")
            summary = a.get("summary", "")
            text = (title + " " + summary).lower()
            if not any(kw in text for kw in MACRO_KEYWORDS):
                continue
            url_link = a.get("url", "")
            key = title[:60].lower()
            if key in seen:
                continue
            seen.add(key)
            results.append({
                "title": title,
                "summary": summary[:180] if summary else "",
                "url": url_link,
                "date": a.get("created_at", "")[:16].replace("T", " "),
                "source": a.get("source", ""),
            })
            if len(results) >= 15:
                break
        logger.info(f"  Alpaca macro news: {len(results)} articles")
        return results
    except Exception as e:
        logger.warning(f"  Alpaca news failed: {e}")
        return _fetch_rss_macro_news()


def _fetch_rss_macro_news() -> list[dict]:
    """Fetch macro news from Google News RSS using macro keyword queries."""
    from xml.etree import ElementTree as ET
    from email.utils import parsedate_to_datetime
    from datetime import datetime, timezone, timedelta
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    seen = set()
    results = []
    for query in MACRO_QUERIES[:5]:
        try:
            q = query.replace(" ", "+")
            url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
            resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item"):
                title = item.findtext("title", "")
                link  = item.findtext("link", "")
                desc  = item.findtext("description", "")
                pub   = item.findtext("pubDate", "")
                if not title:
                    continue
                text = (title + " " + desc).lower()
                if not any(kw in text for kw in MACRO_KEYWORDS):
                    continue
                try:
                    pub_dt = parsedate_to_datetime(pub)
                    if pub_dt < cutoff:
                        continue
                    date_label = pub_dt.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    continue
                key = title[:60].lower()
                if key in seen:
                    continue
                seen.add(key)
                # Strip HTML from description
                import re
                summary = re.sub(r"<[^>]+>", "", desc).strip()[:180]
                results.append({
                    "title": title,
                    "summary": summary,
                    "url": link,
                    "date": date_label,
                    "source": "Google News",
                })
                if len(results) >= 15:
                    break
        except Exception as e:
            logger.warning(f"  RSS macro news failed for query '{query}': {e}")
        if len(results) >= 15:
            break
    results.sort(key=lambda x: x["date"], reverse=True)
    logger.info(f"  RSS macro news: {len(results)} articles")
    return results


def _build_price_cache(scanner_prices: dict) -> dict:
    """Build prices.json: S&P 500 + Russell 2000 closing prices + today's scanner stocks."""
    import yfinance as yf
    import pandas as pd

    prices = dict(scanner_prices)  # start with today's scanner stocks

    def _fetch_tickers_prices(tickers: list[str]) -> dict:
        if not tickers:
            return {}
        try:
            data = yf.download(tickers, period="5d", interval="1d", auto_adjust=True, progress=False)
            closes = data["Close"].dropna(thresh=2, axis=1)
            result = {}
            for col in closes.columns:
                col_data = closes[col].dropna()
                if len(col_data) >= 2:
                    price = float(col_data.iloc[-1])
                    prev  = float(col_data.iloc[-2])
                    result[str(col)] = {
                        "price": round(price, 2),
                        "change_pct": round((price - prev) / prev * 100, 2) if prev else None,
                    }
            return result
        except Exception as e:
            logger.warning(f"  Price batch failed: {e}")
            return {}

    # S&P 500
    try:
        r = requests.get(
            "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
            timeout=15
        )
        sp500 = [line.split(",")[0].strip().replace(".", "-") for line in r.text.strip().split("\n")[1:] if line]
        logger.info(f"  Fetching prices for {len(sp500)} S&P 500 tickers...")
        prices.update(_fetch_tickers_prices(sp500))
        logger.info(f"  prices.json now: {len(prices)} tickers")
    except Exception as e:
        logger.warning(f"  S&P 500 price fetch failed: {e}")

    # Russell 2000 (IWM holdings from iShares)
    try:
        r = requests.get(
            "https://www.ishares.com/us/products/239714/IWM/1467271812596.ajax?fileType=csv&fileName=IWM_holdings&dataType=fund",
            headers={"User-Agent": "Mozilla/5.0"}, timeout=20
        )
        r2k = []
        for line in r.text.strip().split("\n"):
            parts = line.split(",")
            if len(parts) >= 2:
                t = parts[0].strip().strip('"')
                # Valid US stock ticker: 1-5 alpha chars, no $ or special prefix
                if 1 <= len(t) <= 5 and t.replace("-", "").isalpha() and t[0].isalpha():
                    r2k.append(t.replace(".", "-"))
        new_tickers = [t for t in r2k if t not in prices]
        logger.info(f"  Fetching prices for {len(new_tickers)} Russell 2000 tickers...")
        prices.update(_fetch_tickers_prices(new_tickers))
        logger.info(f"  prices.json now: {len(prices)} tickers")
    except Exception as e:
        logger.warning(f"  Russell 2000 price fetch failed: {e}")

    return prices


def fetch_all_tickers() -> list[dict]:
    """Fetch complete US stock ticker list from SEC EDGAR (free, no API key)."""
    try:
        url = "https://www.sec.gov/files/company_tickers.json"
        resp = requests.get(url, timeout=15, headers={"User-Agent": "thematic-scanner research@example.com"})
        resp.raise_for_status()
        data = resp.json()
        tickers = [
            {"ticker": v["ticker"].upper(), "company": v["title"]}
            for v in data.values()
            if v.get("ticker") and v.get("title")
        ]
        logger.info(f"  SEC ticker list: {len(tickers)} tickers")
        return tickers
    except Exception as e:
        logger.warning(f"  SEC ticker fetch failed: {e}")
        return []


# ETF → theme mapping — loaded from public/etf_map.json (single source of truth).
# To add a new ETF: edit public/etf_map.json only — scraper, etf_rs_builder, and App.js
# all read from the same file automatically.
def _load_etf_map() -> dict:
    p = Path(__file__).parent / "public" / "etf_map.json"
    try:
        import json as _json
        return _json.loads(p.read_text(encoding="utf-8"))
    except Exception as _e:
        logger.warning(f"Could not load etf_map.json ({_e}) — falling back to hardcoded map")
        return {}

_THEME_ETF_MAP = _load_etf_map() or {
    # ── Technology & Innovation ──────────────────────────────────────────────
    "Artificial Intelligence":           "AIQ",
    "Semiconductors":                    "SOXX",
    "Memory & Semiconductors":           "DRAM",
    "Cloud Computing":                   "WCLD",
    "Cloud Computing Alt":               "CLOU",
    "Cloud Computing Alt2":              "SKYY",
    "Cybersecurity":                     "CIBR",
    "Cybersecurity Alt":                 "BUG",
    "Cybersecurity Alt2":                "HACK",
    "Software":                          "IGV",
    "Disruptive Innovation":             "ARKK",
    "ARK Next Gen Internet":             "ARKW",
    "ARK FinTech Innovation":            "ARKF",
    "Internet of Things":                "SNSR",
    "FinTech":                           "FINX",
    "Quantum Computing":                 "QTUM",
    "5G Connectivity":                   "FIVG",

    # ── Energy & Resources ───────────────────────────────────────────────────
    "Energy Renewable":                  "ICLN",
    "Solar Energy":                      "TAN",
    "Wind Energy":                       "FAN",
    "Hydrogen":                          "HYDR",
    "Smart Grid":                        "GRID",
    "Uranium & Nuclear":                 "URA",
    "Nuclear Renaissance":               "NUKZ",
    "Nuclear Energy":                    "NLR",
    "Energy Traditional":                "XLE",
    "Commodities Energy":                "USO",
    "Commodities Metals":                "GDX",
    "Gold Miners Alt":                   "RING",
    "Silver Miners":                     "SILJ",
    "Copper Miners":                     "COPX",
    "Metals & Mining":                   "PICK",
    "Rare Earth & Strategic Metals":     "REMX",
    "Commodities Agriculture":           "DBA",

    # ── Mobility & Industrials ───────────────────────────────────────────────
    "Electric Vehicles":                 "LIT",
    "Autonomous Systems":                "DRIV",
    "ARK Autonomous Tech & Robotics":    "ARKQ",
    "Robotics":                          "BOTZ",
    "Industrial Automation":             "ROBO",
    "Defense & Aerospace":               "ITA",
    "Transportation & Logistics":        "XTN",
    "Airlines & Travel":                 "JETS",
    "Infrastructure":                    "PAVE",
    "Global Infrastructure":             "GUNR",
    "Homebuilders":                      "ITB",
    "Homebuilders Alt":                  "XHB",

    # ── Healthcare & Life Sciences ───────────────────────────────────────────
    "Healthcare & Biotech":              "XBI",
    "Aging Population & Longevity":      "IHF",
    "Genomics":                          "GNOM",
    "ARK Genomic Revolution":            "ARKG",

    # ── Finance & Crypto ─────────────────────────────────────────────────────
    "Crypto & Blockchain":               "BLOK",
    "Cannabis":                          "MSOS",
    "Regional Banks":                    "KRE",

    # ── Consumer & Media ─────────────────────────────────────────────────────
    "E-Commerce":                        "IBUY",
    "Social Media":                      "SOCL",
    "Digital Entertainment":             "HERO",
    "Virtual & Augmented Reality":       "METV",
    "Sports Betting & iGaming":          "BETZ",

    # ── Space, Environment & Agriculture ────────────────────────────────────
    "Space Tech":                        "UFO",
    "ARK Space Exploration":             "ARKX",
    "Environmental Sustainability":      "ESGU",
    "Agriculture & FoodTech":            "MOO",

    # ── Broad Sector (for Finviz theme matching) ─────────────────────────────
    "Industrials":                       "XLI",
    "Consumer Staples":                  "XLP",
    "Consumer Discretionary":            "XLY",
    "Financials":                        "XLF",
    "Telecommunications":                "XLC",
    "Telecom":                           "FCOM",
    "Real Estate & REITs":               "VNQ",
    "Real Estate":                       "VNQ",
    "Materials & Mining":                "XLB",
    "Consumer Goods":                    "XLY",

    # ── Aliases (Finviz sub-theme name variants) ─────────────────────────────
    "Clean Energy & Utilities":          "ICLN",
    "Healthy Food & Nutrition":          "MOO",
    "Agriculture & Food":                "MOO",
    "Internet & E-Commerce":             "IBUY",
    "Media & Entertainment":             "SOCL",
    "Software & Cloud":                  "IGV",
    "Fintech":                           "FINX",
    "E-commerce":                        "IBUY",

    # ── Additional ETFs (synced with App.js THEME_ETF_MAP) ───────────────────
    "Meme Stocks":                       "MEME",
    "Crypto Mining":                     "WGMI",
    "Clean Energy Alt":                  "PBW",
    "Volatility":                        "SVIX",
    "Social Media Alt":                  "BUZZ",
    "Defense & Aerospace Equal":         "XAR",
    "South Korea Equities":              "EWY",
    "EV & Future Transport":             "FDRV",
    "Software Equal Weight":             "XSW",
    "Semiconductors Equal":              "XSD",
    "Semiconductors Giants":             "SMH",
    "AI & Tech Active":                  "BAI",
    "Natural Gas":                       "UNG",
    "Space Economy":                     "NASA",
    "Telecom Services":                  "XTL",
    "S&P 500 Momentum":                  "SPMO",
    "Steel":                             "SLX",
    "Argentina Equities":                "ARGT",
    "Internet Giants":                   "FDN",
    "Metals & Mining Equal":             "XME",
    "Telecommunications Services":       "IYZ",
    "Transportation":                    "IYT",

    # ── Jeff Sun's 53 Equal-Weight Industry Group ETFs ───────────────────────
    "Natural Gas Producers":             "FCG",
    "Banking Equal Weight":              "KBE",
    "Energy Equipment":                  "XES",
    "Silver Miners":                     "SIL",
    "Real Estate Schwab":                "SCHH",
    "Capital Markets Equal":             "KCE",
    "Leisure & Entertainment":           "PEJ",
    "Pharma Equal Weight":               "XPH",
    "Insurance Equal Weight":            "KIE",
    "Esports & Gaming":                  "ESPO",
    "IBD 50":                            "FFTY",
    "Medical Devices":                   "IHI",
    "MLP & Midstream":                   "AMLP",
    "Oil & Gas Equal Weight":            "XOP",
    "Gold":                              "GLD",
    "Biotech Equal Weight":              "PBE",
    "Healthcare Equipment Equal":        "XHE",
    "Homebuilders Equal":                "XHB",
}


def fetch_etf_holdings(etf_ticker: str, _max_attempts: int = 3) -> list:
    """Fetch top holdings for an ETF via yfinance. Returns [] on any failure.

    Foreign-listed tickers (non-US exchanges, e.g. 600900.SS, VWS.CO, SUZLON.BO)
    are excluded — only US-listed stocks and ADRs are kept.  A ticker is
    considered foreign if it contains a '.' whose suffix matches a known
    non-US exchange code.

    Yahoo's per-ticker funds-data endpoint rate-limits hard on rapid
    sequential requests (this fn is called ~210x back-to-back) — a failure
    is usually a throttle blip, not a real per-ticker error. That throttle
    can show up two ways: a raised exception, OR a "successful" call that
    just comes back with empty top_holdings — retry on both, not just the
    exception path (an empty-but-no-error response used to fall straight
    through with zero retries).
    """
    import re
    _FOREIGN_SUFFIX_RE = re.compile(
        r"\.(SS|SZ|HK|CO|SA|BO|NS|LS|PA|DE|MC|MI|AS|BR|OL|ST|HE|TA"
        r"|L|AX|TO|T|KS|KQ|TW|VX|ME|JK|BK|NZ|SG|MX|AT|WA|VI|BE|IR|IC|TL|SW|BA|MU|CL|LM|SN|IS)$",
        re.IGNORECASE,
    )

    for attempt in range(1, _max_attempts + 1):
        try:
            import yfinance as yf
            t = yf.Ticker(etf_ticker)
            fd = t.get_funds_data()
            th = fd.top_holdings if fd is not None else None
            if th is None or th.empty:
                raise ValueError("empty top_holdings")
            rows = []
            skipped = 0
            for sym, row in th.iterrows():
                ticker = str(sym).strip()
                # Drop foreign-listed tickers
                if _FOREIGN_SUFFIX_RE.search(ticker):
                    skipped += 1
                    continue
                # Drop money market funds, cash equivalents and non-equity instruments.
                # These show up as holdings when an ETF parks cash (e.g. FGXXX, VMFXX,
                # SGOV, BIL) — identified by ending in ≥2 X's, or known cash/mm names.
                name = str(row.get("Name", "")).strip()
                name_lower = name.lower()
                if (ticker.upper().endswith("XX") or ticker.upper().endswith("XXX")
                        or any(kw in name_lower for kw in (
                            "money market", "government oblig", "cash", "treasury",
                            "liquidity fund", "prime fund", "reserve fund",
                        ))):
                    skipped += 1
                    logger.debug(f"  Skipping cash/MM holding: {ticker} ({name})")
                    continue
                pct = float(row.get("Holding Percent", 0)) * 100
                rows.append({"ticker": ticker, "name": name, "weight": round(pct, 2)})
            rows.sort(key=lambda x: x["weight"], reverse=True)
            logger.info(
                f"  ETF holdings: {etf_ticker} → {len(rows)} holdings"
                + (f" ({skipped} foreign-listed removed)" if skipped else "")
                + (f" (attempt {attempt})" if attempt > 1 else "")
            )
            return rows
        except Exception as e:
            if attempt < _max_attempts:
                backoff = (3.0 if CI else 1.5) * attempt
                logger.warning(f"  ETF holdings failed for {etf_ticker} ({e}) — retrying after {backoff}s (attempt {attempt}/{_max_attempts})")
                time.sleep(backoff)
            else:
                logger.warning(f"  ETF holdings failed for {etf_ticker} after {_max_attempts} attempts: {e}")
                return []


def keep_previous_holdings(holdings: dict, previous: dict) -> tuple[dict, list[str]]:
    """An ETF Yahoo returned nothing for keeps the stocks (ticker / name / weight) of the previous file, so a rate-limited run does not blank
    its popup; the prices and returns are filled in fresh afterwards like any other.  ETFs that had none before stay empty.  Pure (tested).
    Returns (holdings, ETFs kept)."""
    out, kept = dict(holdings), []
    for etf, rows in holdings.items():
        old = [r for r in (previous.get(etf) or []) if r.get("ticker")]
        if not rows and old:
            out[etf] = [{"ticker": r["ticker"], "name": r.get("name"), "weight": r.get("weight")} for r in old]
            kept.append(etf)
    return out, sorted(kept)


# ETF holdings are published with the fund's own local tickers. Anything you can't trade from a US brokerage is noise
# on this dashboard, so holdings are narrowed to US-tradable names before enrichment:
#   1. local lines that have an NYSE/Nasdaq-listed equivalent are renamed to it (B3 prefs -> ADRs, TSXV/NEO -> Nasdaq);
#   2. everything else must resolve on a US exchange (TradingView "america", else yfinance's exchange), or it is dropped.
# Unknown results (network errors) KEEP the row - a transient failure must never delete real holdings.
_US_TICKER_FOR_LOCAL_HOLDING = {
    "PETR4":    "PBR.A",   # Petrobras preferred (B3)   -> NYSE ADR
    "ITUB4":    "ITUB",    # Itau Unibanco pref (B3)    -> NYSE ADR
    "BBDC4":    "BBD",     # Bradesco pref (B3)         -> NYSE ADR
    "ANDINA-B": "AKO.B",   # Embotelladora Andina B     -> NYSE ADR
    "HELP.NE":  "HELP",    # Helus Pharma (NEO)         -> Nasdaq
    "HITI.V":   "HITI",    # High Tide (TSXV)           -> Nasdaq
    "PSKY":     "SKYD",    # Paramount Skydance: US ticker is SKYD (NYSE); PSKY is not a tradable US symbol
}
# Still reported by some ETF sources / Yahoo but with no US ticker to trade (confirmed by the user) - always dropped.
_NO_US_TICKER = {"QRVO"}
_YF_US_EXCHANGES = {"NMS", "NGM", "NCM", "NAS", "NYQ", "ASE", "PCX", "BTS", "OQB", "PNK", "OBB"}   # Nasdaq / NYSE / American / Arca / Cboe / OTC


def _yf_exchange(ticker: str):
    """yfinance exchange code; '' = confirmed unknown to Yahoo; None = couldn't tell (transient failure)."""
    try:
        import yfinance as yf
        tk = yf.Ticker(ticker)
        ex = (tk.info or {}).get("exchange")
        if ex:
            return ex
        hist = tk.history(period="5d")
        return "" if hist is None or hist.empty else "?"
    except Exception:
        return None


def restrict_holdings_to_us_tradable(etf_holdings_dict: dict) -> dict:
    """Return a copy of {etf: [holding,...]} containing only holdings tradable in the US (see block comment above)."""
    mapped: dict[str, list] = {}
    renamed = 0
    for etf, holdings in etf_holdings_dict.items():
        out, seen = [], {}
        for h in holdings:
            h = dict(h)
            if h.get("ticker") in _NO_US_TICKER:
                continue
            us = _US_TICKER_FOR_LOCAL_HOLDING.get(h.get("ticker"))
            if us:
                h["local_ticker"], h["ticker"] = h["ticker"], us
                renamed += 1
            if h["ticker"] in seen:                       # a mapped line landed on a ticker the ETF already lists
                prev = seen[h["ticker"]]
                if isinstance(prev.get("weight"), (int, float)) and isinstance(h.get("weight"), (int, float)):
                    prev["weight"] = round(prev["weight"] + h["weight"], 4)
                continue
            seen[h["ticker"]] = h
            out.append(h)
        mapped[etf] = out

    tickers = sorted({h["ticker"] for hs in mapped.values() for h in hs if h.get("ticker")})
    found: set[str] = set()
    try:
        from tradingview_screener import Query, col as tv_col  # type: ignore
        tv_alias = {t.replace("-", "."): t for t in tickers if "-" in t}      # BRK-B -> BRK.B
        asked = [t.replace("-", ".") for t in tickers]
        for i in range(0, len(asked), 1500):
            chunk = asked[i : i + 1500]
            _, df = (Query().select("name").where(tv_col("name").isin(chunk)).set_markets("america")
                     .limit(len(chunk) + 50).get_scanner_data())
            for n in df["name"].tolist():
                found.add(tv_alias.get(str(n), str(n)))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"US-tradable filter skipped: TradingView lookup failed ({exc}); holdings left unfiltered")
        return mapped
    if len(found) < 0.5 * len(tickers):
        logger.warning(f"US-tradable filter skipped: TradingView resolved only {len(found)}/{len(tickers)} tickers")
        return mapped

    drop: set[str] = set()
    for t in tickers:
        if t in found:
            continue
        ex = _yf_exchange(t)
        if ex is None or ex == "?":
            logger.info(f"  US check inconclusive for {t} - keeping")
        elif ex == "" or ex not in _YF_US_EXCHANGES:
            drop.add(t)
    names = {h["ticker"]: h.get("name", "") for hs in mapped.values() for h in hs}
    if drop:
        logger.info(f"Dropping {len(drop)} non-US holdings: " + ", ".join(f"{t} ({names.get(t, '')[:24]})" for t in sorted(drop)))
    logger.info(f"US-tradable holdings filter: {renamed} local lines mapped to US tickers, {len(drop)} non-US tickers dropped")
    return {etf: [h for h in hs if h["ticker"] not in drop] for etf, hs in mapped.items()}


# TradingView column -> output key. YTD / 1Y can't come from the 7-month yfinance download the holdings enrichment
# uses, and the short windows are only used to fill holdings yfinance failed on.
_TV_HOLDING_PERF = [
    ("change",   "perf_1d"),
    ("Perf.W",   "perf_1w"),
    ("Perf.1M",  "perf_1m"),
    ("Perf.3M",  "perf_3m"),
    ("Perf.6M",  "perf_6m"),
    ("Perf.YTD", "perf_ytd"),
    ("Perf.Y",   "perf_1y"),
]


def _tv_perf_from_row(row) -> dict:
    """{perf_* : float} from one TradingView scanner row; periods TradingView has no value for are omitted."""
    out = {}
    for tv_field, key in _TV_HOLDING_PERF:
        try:
            v = float(row.get(tv_field))
        except (TypeError, ValueError):
            continue
        if v == v:   # drop NaN
            out[key] = round(v, 2)
    return out


ETF_HOLDING_MIN_CAP = 500e6   # ETF holdings below this market cap are dropped in enrich_etf_holdings


def enrich_etf_holdings(etf_holdings_dict: dict) -> dict:
    """
    Enrich all ETF holdings with price, 1D/1W/1M perf, ADR%, and RS score.
    Downloads 6 months of daily OHLC data in a single yfinance batch call.
    RS is a percentile rank within the combined universe of all ETF holding tickers.
    """
    import yfinance as yf

    etf_holdings_dict = restrict_holdings_to_us_tradable(etf_holdings_dict)

    # Collect all unique tickers across all ETFs
    all_tickers = sorted({
        h["ticker"]
        for holdings in etf_holdings_dict.values()
        for h in holdings
    })
    if not all_tickers:
        return etf_holdings_dict

    logger.info(f"Enriching {len(all_tickers)} ETF holding tickers with price/perf data...")
    try:
        hist = yf.download(
            all_tickers, period="7mo", interval="1d",
            auto_adjust=True, progress=False, group_by="ticker"
        )
        if hist is None or hist.empty:
            logger.warning("yfinance batch download returned empty for ETF holdings enrichment")
            return etf_holdings_dict
    except Exception as e:
        logger.warning(f"ETF holdings enrichment download failed: {e}")
        return etf_holdings_dict

    trading_days = {"perf_1d": 2, "perf_1w": 5, "perf_1m": 21, "perf_3m": 63, "perf_6m": 126}

    # ── Per-ticker stats ────────────────────────────────────────────────────
    stats: dict[str, dict] = {}
    composites: dict[str, float] = {}   # 6-month return for RS ranking

    for tkr in all_tickers:
        try:
            closes  = hist[tkr]["Close"].dropna()  if len(all_tickers) > 1 else hist["Close"].dropna()
            highs   = hist[tkr]["High"].dropna()   if len(all_tickers) > 1 else hist["High"].dropna()
            lows    = hist[tkr]["Low"].dropna()    if len(all_tickers) > 1 else hist["Low"].dropna()
            opens   = hist[tkr]["Open"].dropna()   if len(all_tickers) > 1 else hist["Open"].dropna()
            volumes = hist[tkr]["Volume"].dropna() if len(all_tickers) > 1 else hist["Volume"].dropna()
        except Exception:
            continue

        if len(closes) < 2:
            continue

        price = round(float(closes.iloc[-1]), 2)

        perfs = {}
        for key, days in trading_days.items():
            if len(closes) >= days:
                perfs[key] = round(float((closes.iloc[-1] / closes.iloc[-days] - 1) * 100), 2)
            else:
                perfs[key] = None

        # ADR% — 20-day average (High − Low) / Close
        n_adr = min(20, len(highs), len(lows), len(closes))
        adr_pct = None
        if n_adr > 0:
            try:
                adr_pct = round(
                    float(((highs.iloc[-n_adr:].values - lows.iloc[-n_adr:].values)
                           / closes.iloc[-n_adr:].values).mean() * 100), 1
                )
            except Exception:
                pass

        # 6-month return for RS computation
        days_6m = min(126, len(closes) - 1)
        if days_6m > 0:
            composites[tkr] = float((closes.iloc[-1] / closes.iloc[-days_6m - 1] - 1) * 100)

        # Dollar volume — last day's close × volume
        dollar_volume = None
        if len(volumes) > 0 and price is not None:
            try:
                dollar_volume = round(float(volumes.iloc[-1]) * price)
            except Exception:
                pass

        # Relative volume — today's volume vs its own 20-day average
        rvol = None
        n_rvol = min(20, len(volumes) - 1)
        if n_rvol > 0:
            try:
                avg_vol = float(volumes.iloc[-n_rvol - 1:-1].mean())
                if avg_vol > 0:
                    rvol = round(float(volumes.iloc[-1]) / avg_vol, 2)
            except Exception:
                pass

        # % change vs today's own open (distinct from perf_1d, which is close
        # vs prior close and absorbs overnight/pre-market gaps)
        perf_intraday = None
        if len(opens) > 0:
            try:
                open_px = float(opens.iloc[-1])
                if open_px > 0:
                    perf_intraday = round((price / open_px - 1) * 100, 2)
            except Exception:
                pass

        # 30-day OHLCV bars for setup classification — sliced from the same
        # history already downloaded above, no extra requests.
        n_bars = min(30, len(highs), len(lows), len(closes), len(volumes))
        bars_30d = []
        if n_bars > 0:
            try:
                for h, l, c, v in zip(highs.iloc[-n_bars:], lows.iloc[-n_bars:],
                                       closes.iloc[-n_bars:], volumes.iloc[-n_bars:]):
                    bars_30d.append({"h": float(h), "l": float(l), "c": float(c), "v": float(v)})
            except Exception:
                bars_30d = []
        setup_label = _classify_setup(bars_30d, rvol)

        stats[tkr] = {"price": price, "adr_pct": adr_pct, "dollar_volume": dollar_volume,
                      "perf_intraday": perf_intraday, "rvol": rvol,
                      "setup_label": setup_label, **perfs}

    # ── RS percentile within the ETF holdings universe ──────────────────────
    rs_lookup: dict[str, int] = {}
    if composites:
        all_vals = sorted(composites.values())
        n = len(all_vals)
        rs_lookup = {
            tkr: max(1, min(99, round(sum(1 for v in all_vals if v < comp) / n * 98) + 1))
            for tkr, comp in composites.items()
        }

    # ── Fetch company names + $Vol from TradingView screener (US tickers only) ──
    # description → full company name  |  average_volume_10d_calc × close → $Vol
    # Foreign tickers (contain ".") fall back to ETF holding name / yfinance $Vol.
    company_names: dict[str, str] = {}
    tv_dollar_volumes: dict[str, int] = {}
    tv_mkt_caps: dict[str, float] = {}
    tv_perf: dict[str, dict] = {}      # TradingView perf_* (YTD/1Y always; short windows only fill yfinance gaps)
    tv_closes: dict[str, float] = {}
    us_tickers = [t for t in all_tickers if "." not in t]
    tv_alias = {t.replace("-", "."): t for t in us_tickers if "-" in t}   # TradingView writes class shares with a dot: BRK-B -> BRK.B
    if us_tickers:
        try:
            from tradingview_screener import Query, col as tv_col  # type: ignore
            logger.info(
                f"Fetching company names + $Vol + mkt cap from TradingView for {len(us_tickers)} US ETF tickers …"
            )
            batch_size = 1500
            for i in range(0, len(us_tickers), batch_size):
                chunk = [t.replace("-", ".") for t in us_tickers[i : i + batch_size]]
                try:
                    _, df = (
                        Query()
                        .select("name", "description", "close", "average_volume_10d_calc",
                                "market_cap_basic", *[c for c, _ in _TV_HOLDING_PERF])
                        .where(tv_col("name").isin(chunk))
                        .limit(len(chunk) + 50)
                        .get_scanner_data()
                    )
                    for _, row in df.iterrows():
                        tkr = tv_alias.get(str(row["name"]), str(row["name"]))
                        desc = str(row.get("description", "")).strip()
                        if desc:
                            company_names[tkr] = desc
                        try:
                            tv_close   = float(row["close"])
                            tv_avg_vol = float(row["average_volume_10d_calc"])
                            if tv_close > 0 and tv_avg_vol > 0:
                                tv_dollar_volumes[tkr] = round(tv_close * tv_avg_vol)
                        except (TypeError, ValueError, KeyError):
                            pass
                        try:
                            mc = float(row["market_cap_basic"])
                            if mc > 0:
                                tv_mkt_caps[tkr] = mc
                        except (TypeError, ValueError, KeyError):
                            pass
                        perf_row = _tv_perf_from_row(row)
                        if perf_row:
                            tv_perf[tkr] = perf_row
                        try:
                            if float(row["close"]) > 0:
                                tv_closes[tkr] = round(float(row["close"]), 2)
                        except (TypeError, ValueError, KeyError):
                            pass
                except Exception as exc:
                    logger.warning(f"TradingView ETF enrichment batch {i} failed: {exc}")
            logger.info(
                f"  ETF TV enrichment: {len(company_names)} names, "
                f"{len(tv_dollar_volumes)} $Vol, {len(tv_mkt_caps)} mkt caps "
                f"resolved / {len(us_tickers)} US tickers"
            )
        except ImportError:
            logger.warning("tradingview_screener not available; using ETF holding names / yfinance $Vol as fallback")

    # ── Apply to holdings ────────────────────────────────────────────────────
    enriched: dict[str, list] = {}
    for etf_ticker, holdings in etf_holdings_dict.items():
        enriched[etf_ticker] = []
        for h in holdings:
            new_h = dict(h)
            s = stats.get(h["ticker"], {})
            tvp = tv_perf.get(h["ticker"], {})
            new_h["price"]         = s.get("price") if s.get("price") is not None else tv_closes.get(h["ticker"])
            new_h["perf_intraday"] = s.get("perf_intraday")
            new_h["rvol"]          = s.get("rvol")
            new_h["setup_label"]   = s.get("setup_label")
            for _k in ("perf_1d", "perf_1w", "perf_1m", "perf_3m", "perf_6m"):
                new_h[_k] = s.get(_k) if s.get(_k) is not None else tvp.get(_k)
            new_h["perf_ytd"]      = tvp.get("perf_ytd")
            new_h["perf_1y"]       = tvp.get("perf_1y")
            new_h["adr_pct"]       = s.get("adr_pct")
            # $Vol: TradingView avg 10-day dollar volume (primary),
            # yfinance last-day price×volume as fallback.
            new_h["dollar_volume"] = tv_dollar_volumes.get(h["ticker"]) or s.get("dollar_volume")
            new_h["rs"]            = rs_lookup.get(h["ticker"])
            new_h["mkt_cap"]       = tv_mkt_caps.get(h["ticker"])
            # Under $500M market cap is not tradable for this dashboard (and has no panel data): drop the line. Unknown caps (failed lookup) stay.
            if new_h["mkt_cap"] is not None and new_h["mkt_cap"] < ETF_HOLDING_MIN_CAP:
                continue
            # Full company name: TradingView description (primary),
            # ETF holding name as fallback for foreign/unlisted tickers.
            new_h["name"] = company_names.get(h["ticker"]) or h.get("name", "")
            enriched[etf_ticker].append(new_h)

    enriched_count = sum(1 for s in stats.values() if s.get("price") is not None)
    logger.info(f"ETF holdings enrichment complete: {enriched_count}/{len(all_tickers)} tickers enriched")
    return enriched


def _classify_etf_signal(detail: dict, closes: list) -> tuple:
    """
    BREAKOUT: Price is above the purple SMA20 line in Finviz (s20 > 0),
              and also above SMA50 and SMA200 to confirm uptrend.

    PULLBACK: Price is approaching or touching the blue SMA50 line in Finviz
              (-3% ≤ s50 ≤ +2%), while still above SMA200 (uptrend intact).

    Returns (signal, level): signal in {'breakout', 'pullback', None}.
    """
    s20  = detail.get("sma20_pct")   # (price / SMA20 − 1) × 100, from Finviz
    s50  = detail.get("sma50_pct")
    s200 = detail.get("sma200_pct")

    if s20 is None or s50 is None or s200 is None:
        return (None, None)

    # ── BREAKOUT: price crossed above purple SMA20 line ──────────────────────
    if s20 > 0 and s50 > 0 and s200 > 0:
        return ("breakout", None)

    # ── PULLBACK: price approaching / touching blue SMA50 line ───────────────
    if -3 <= s50 <= 2 and s200 > 0:
        return ("pullback", "SMA50")

    return (None, None)


def build_etf_signals(unique_etfs: list) -> list:
    """Fetch technicals for each theme ETF and flag breakout / support setups.

    Returns a list (breakouts first, then supports) telling the dashboard
    which themes are worth watching next.
    """
    etf_theme = {}
    for theme, etf in _THEME_ETF_MAP.items():
        etf_theme.setdefault(etf, theme)

    signals = []
    for etf in unique_etfs:
        detail = fetch_stock_detail(etf)
        _sleep()
        if not detail:
            logger.warning(f"  ETF signal: no detail for {etf}")
            continue
        closes = fetch_sparkline(etf).get("sparkline", [])
        _sleep()
        signal, level = _classify_etf_signal(detail, closes)
        if signal is None:
            continue
        # Breakout requires positive 1M AND 3M momentum (trending up).
        # Pullback allows negative 1M — price is pulling back by definition.
        perf_1m = detail.get("perf_1m") or 0
        perf_3m = detail.get("perf_3m") or 0
        if signal == "breakout" and (perf_1m <= 0 or perf_3m < 8):
            logger.info(f"  ETF signal: {etf} breakout skipped (1M {perf_1m:.1f}% or 3M {perf_3m:.1f}% < 8%)")
            continue
        signals.append({
            "etf": etf,
            "theme": etf_theme.get(etf, etf),
            "signal": signal,
            "level": level,
            "price": detail.get("price"),
            "perf_1d": detail.get("perf_1d"),
            "perf_1w": detail.get("perf_1w"),
            "perf_1m": detail.get("perf_1m"),
            "perf_3m": detail.get("perf_3m"),
            "perf_6m": detail.get("perf_6m"),
            "sma20_pct": detail.get("sma20_pct"),
            "sma50_pct": detail.get("sma50_pct"),
            "sma200_pct": detail.get("sma200_pct"),
        })
        logger.info(f"  ETF signal: {etf} → {signal}{(' @ ' + level) if level else ''}")

    signals.sort(key=lambda x: ({"breakout": 0, "pullback": 1}.get(x["signal"], 9),
                                -(x.get("perf_1d") or 0)))
    return signals


def main():
    output = build_data()
    # Never publish an empty scan.  Between ~2026-10-16 and 2026-11-25 the screener pages came back without stock rows (Finviz re-platform) and this script
    # still "succeeded" with 0 themes / 0 stocks, so the committed thematic_data.json silently lost every theme drill-down for weeks.  Fail instead: the
    # workflow then retries on a fresh runner, the previous good file stays in place and the failure issue fires.
    _n_stocks = sum(len(sub.get("stocks", [])) for t in output.get("themes", []) for sub in t.get("subthemes", []))
    if len(output.get("themes", [])) < 3 or _n_stocks < 20:
        logger.error(f"Scan came back empty ({len(output.get('themes', []))} themes, {_n_stocks} stocks) - refusing to write thematic_data.json")
        sys.exit(1)
    sp500_prices = output.pop("_sp500_prices", {})

    # Load manual holdings overrides (for ETFs using swaps/derivatives yfinance can't see)
    _override_path = Path(__file__).parent / "config" / "etf_holdings_override.json"
    try:
        etf_holdings_override: dict = json.loads(_override_path.read_text(encoding="utf-8"))
        etf_holdings_override.pop("_comment", None)   # strip doc key
        logger.info(f"Loaded ETF holdings overrides for: {sorted(etf_holdings_override.keys())}")
    except Exception as _e:
        logger.warning(f"Could not load etf_holdings_override.json ({_e}) — no overrides applied")
        etf_holdings_override = {}

    # Pre-fetch ETF holdings for all unique ETFs in the theme map
    unique_etfs = sorted(set(_THEME_ETF_MAP.values()))
    logger.info(f"Fetching ETF holdings for {len(unique_etfs)} ETFs...")
    etf_holdings = {}
    n_fetched, n_attempted = 0, 0
    for etf in unique_etfs:
        if etf in etf_holdings_override:
            logger.info(f"  {etf}: using manual override ({len(etf_holdings_override[etf])} holdings)")
            etf_holdings[etf] = etf_holdings_override[etf]
        else:
            n_attempted += 1
            etf_holdings[etf] = fetch_etf_holdings(etf)
            if etf_holdings[etf]:
                n_fetched += 1
            # Polite delay — Yahoo throttles this endpoint hard on unthrottled
            # sequential CI requests, which silently emptied ~209/210 ETFs' worth
            # of holdings modals on 2026-09-11 before this was added.
            _sleep()
    if n_attempted:
        (logger.error if n_fetched < n_attempted * 0.5 else logger.info)(
            f"ETF holdings: {n_fetched}/{n_attempted} fetched successfully (non-override)"
        )
    # Yahoo sometimes refuses a whole stretch of these requests (2026-11-26 and 11-30: 21 ETFs, AIQ ... CHIQ, came back empty).  ETFs that had
    # holdings in the previous file are asked once more after a pause; any still empty keep the previous list.
    try:
        previous = json.loads(Path("public/thematic_data.json").read_text(encoding="utf-8")).get("etf_holdings", {})
    except Exception:       # noqa: BLE001
        previous = {}
    lost = [e for e in unique_etfs if not etf_holdings.get(e) and previous.get(e)]
    if lost:
        logger.warning(f"ETF holdings: {len(lost)} ETFs that had holdings came back empty - asking again after a pause: {lost[:25]}")
        time.sleep(60 if CI else 5)
        for etf in lost:
            etf_holdings[etf] = fetch_etf_holdings(etf)
            _sleep()
        etf_holdings, kept = keep_previous_holdings(etf_holdings, previous)
        if kept:
            logger.warning(f"ETF holdings: kept the previous list for {len(kept)} ETFs: {kept}")
            if CI:
                print(f"::warning::Yahoo returned no holdings for {len(kept)} ETFs; their previous lists are kept: {', '.join(kept[:25])}", flush=True)
    etf_holdings = enrich_etf_holdings(etf_holdings)   # add price/perf/RS
    output["etf_holdings"] = etf_holdings

    # Scan all unique theme ETFs — let technical conditions (breakout/support) do the filtering.
    # Theme ranking is too volatile to use as a candidate filter; good setups like UFO or SNSR
    # can appear on days when their theme is outside the top 10.
    all_theme_etfs = sorted(set(_THEME_ETF_MAP.values()))
    logger.info(f"Building ETF breakout / support signals for all {len(all_theme_etfs)} theme ETFs")
    output["etf_signals"] = build_etf_signals(all_theme_etfs)

    out_path = Path("public/thematic_data.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Sanitise NaN/Inf before writing — json.dumps(allow_nan=False) raises ValueError
    # if any float slips through from yfinance or division-by-zero. Replace with None.
    import math as _math
    def _sanitise(obj):
        if isinstance(obj, float):
            return None if (_math.isnan(obj) or _math.isinf(obj)) else obj
        if isinstance(obj, dict):
            return {k: _sanitise(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_sanitise(v) for v in obj]
        return obj

    output = _sanitise(output)
    out_path.write_text(json.dumps(output, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")

    # Write public/ibkr_themes.json — non-fatal if IBKR is unavailable
    try:
        from ibkr_themes import build_ibkr_themes
        logger.info("Running ibkr_themes pipeline...")
        build_ibkr_themes()
    except Exception as _ibt_err:
        logger.warning(f"ibkr_themes failed (non-fatal): {_ibt_err}")

    logger.info("Fetching SEC ticker list...")
    all_tickers = fetch_all_tickers()
    ticker_path = Path("public/all_tickers.json")
    ticker_path.write_text(json.dumps(all_tickers, ensure_ascii=False), encoding="utf-8")
    logger.info(f"Output → {ticker_path}")

    # Build prices.json — scanner stocks + S&P 500 + Russell 2000
    scanner_prices = {}
    for th in output["themes"]:
        for sub in th.get("subthemes", []):
            for s in sub.get("stocks", []):
                if s.get("ticker") and s.get("price") is not None:
                    scanner_prices[s["ticker"]] = {
                        "price": s["price"],
                        "change_pct": s.get("change_pct") if s.get("change_pct") is not None else s.get("perf_1d"),
                    }
    logger.info(f"Building price cache (S&P 500 + Russell 2000 + scanner)...")
    prices = _build_price_cache(scanner_prices)
    prices_path = Path("public/prices.json")
    prices_path.write_text(json.dumps(prices, ensure_ascii=False), encoding="utf-8")
    logger.info(f"Prices → {prices_path} ({len(prices)} tickers)")

    total = sum(len(sub["stocks"]) for th in output["themes"] for sub in th.get("subthemes", []))
    subs = sum(len(th.get("subthemes", [])) for th in output["themes"])
    logger.info("=" * 60)
    logger.info(f"Done! {len(output['themes'])} themes · {subs} sub-themes · {total} stocks")
    logger.info(f"Output → {out_path}")
    logger.info("=" * 60)


if __name__ == "__main__":
    main()
