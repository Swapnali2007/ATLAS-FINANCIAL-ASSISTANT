import os
import re
import sqlite3
import asyncio
import time
import requests

from dotenv import load_dotenv
from groq import Groq
from pypdf import PdfReader

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
from telegram.request import HTTPXRequest


# ============================================================
# ENVIRONMENT
# ============================================================

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TWELVE_DATA_API_KEY = os.getenv("TWELVE_DATA_API_KEY")

if not TELEGRAM_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN is missing in .env")

if not GROQ_API_KEY:
    raise ValueError("GROQ_API_KEY is missing in .env")


# ============================================================
# CONFIG
# ============================================================

MODEL_NAME = "llama-3.3-70b-versatile"
DB_NAME = "atlas_memory.db"

groq_client = Groq(api_key=GROQ_API_KEY)

# HDFC Top 100 Fund is now HDFC Large Cap Fund.
# MFAPI scheme code used by this project.
HDFC_TOP_100_CODE = "119018"

US_SYMBOLS = {
    "AAPL",
    "MSFT",
    "GOOGL",
    "AMZN",
    "TSLA",
    "NVDA",
    "META",
    "NFLX",
}

COMPANY_SYMBOLS = {
    "APPLE": "AAPL",
    "MICROSOFT": "MSFT",
    "GOOGLE": "GOOGL",
    "ALPHABET": "GOOGL",
    "AMAZON": "AMZN",
    "TESLA": "TSLA",
    "NVIDIA": "NVDA",
    "META": "META",
    "FACEBOOK": "META",
    "NETFLIX": "NFLX",

    "TCS": "TCS",
    "TATA CONSULTANCY SERVICES": "TCS",

    "RELIANCE": "RELIANCE",
    "RELIANCE INDUSTRIES": "RELIANCE",

    "INFOSYS": "INFY",
    "INFY": "INFY",

    "HDFC": "HDFCBANK",
    "HDFC BANK": "HDFCBANK",

    "ICICI": "ICICIBANK",
    "ICICI BANK": "ICICIBANK",

    "SBI": "SBIN",
    "STATE BANK OF INDIA": "SBIN",

    "WIPRO": "WIPRO",

    "HCL": "HCLTECH",
    "HCLTECH": "HCLTECH",

    "ITC": "ITC",

    "BHARTI AIRTEL": "BHARTIARTL",
    "AIRTEL": "BHARTIARTL",

    "LT": "LT",
    "LARSEN": "LT",

    "HINDUNILVR": "HINDUNILVR",
    "HINDUSTAN UNILEVER": "HINDUNILVR",

    "KOTAKBANK": "KOTAKBANK",
    "KOTAK": "KOTAKBANK",

    "AXISBANK": "AXISBANK",
    "AXIS BANK": "AXISBANK",

    "MARUTI": "MARUTI",

    "BAJFINANCE": "BAJFINANCE",
    "BAJAJ FINANCE": "BAJFINANCE",

    "ADANIENT": "ADANIENT",
    "ADANI ENTERPRISES": "ADANIENT",

    "ADANIPORTS": "ADANIPORTS",
    "ADANI PORTS": "ADANIPORTS",
}

INDIAN_NSE_SYMBOLS = (
    set(COMPANY_SYMBOLS.values()) - US_SYMBOLS
)

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/151.0 Safari/537.36"
        )
    }
)


# ============================================================
# HTTP
# ============================================================

def http_get(url, **kwargs):
    kwargs.setdefault("timeout", 25)
    return SESSION.get(url, **kwargs)


# ============================================================
# DATABASE
# ============================================================

def db():
    connection = sqlite3.connect(DB_NAME)
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def init_database():
    connection = db()

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS conversations(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            role TEXT,
            message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS user_preferences(
            user_id TEXT PRIMARY KEY,
            name TEXT,
            role TEXT,
            financial_interests TEXT,
            followed_companies TEXT,
            followed_sectors TEXT,
            monitoring_topics TEXT,
            insight_preferences TEXT,
            briefing_preference TEXT,
            custom_alerts TEXT,
            onboarding_completed INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS watchlist(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            symbol TEXT,
            company_name TEXT,
            enabled INTEGER DEFAULT 1,
            last_price REAL,
            last_checked_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    connection.commit()
    connection.close()


def save_message(uid, role, message):
    connection = db()

    connection.execute(
        """
        INSERT INTO conversations(user_id, role, message)
        VALUES (?, ?, ?)
        """,
        (str(uid), role, message),
    )

    connection.commit()
    connection.close()


def history(uid, n=10):
    connection = db()

    rows = connection.execute(
        """
        SELECT role, message
        FROM conversations
        WHERE user_id=?
        ORDER BY id DESC
        LIMIT ?
        """,
        (str(uid), n),
    ).fetchall()

    connection.close()

    rows.reverse()
    return rows


def prefs(uid):
    connection = db()

    connection.execute(
        """
        INSERT OR IGNORE INTO user_preferences(user_id)
        VALUES (?)
        """,
        (str(uid),),
    )

    connection.commit()

    row = connection.execute(
        """
        SELECT
            user_id,
            name,
            role,
            financial_interests,
            followed_companies,
            followed_sectors,
            monitoring_topics,
            insight_preferences,
            briefing_preference,
            custom_alerts,
            onboarding_completed
        FROM user_preferences
        WHERE user_id=?
        """,
        (str(uid),),
    ).fetchone()

    connection.close()

    keys = [
        "user_id",
        "name",
        "role",
        "financial_interests",
        "followed_companies",
        "followed_sectors",
        "monitoring_topics",
        "insight_preferences",
        "briefing_preference",
        "custom_alerts",
        "onboarding_completed",
    ]

    return dict(zip(keys, row))


def update_prefs(uid, **fields):
    allowed = {
        "name",
        "role",
        "financial_interests",
        "followed_companies",
        "followed_sectors",
        "monitoring_topics",
        "insight_preferences",
        "briefing_preference",
        "custom_alerts",
        "onboarding_completed",
    }

    fields = {
        key: value
        for key, value in fields.items()
        if key in allowed
    }

    if not fields:
        return

    connection = db()

    parts = []
    values = []

    for key, value in fields.items():
        parts.append(f"{key}=?")
        values.append(value)

    parts.append("updated_at=CURRENT_TIMESTAMP")
    values.append(str(uid))

    connection.execute(
        f"""
        UPDATE user_preferences
        SET {",".join(parts)}
        WHERE user_id=?
        """,
        values,
    )

    connection.commit()
    connection.close()


# ============================================================
# NORMALIZATION
# ============================================================

def normalize(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or "")
        .upper()
        .replace("-", " "),
    ).strip()


def is_hdfc_name(name):
    normalized = normalize(name)

    return (
        (
            "HDFC LARGE CAP FUND" in normalized
            or "HDFC TOP 100 FUND" in normalized
        )
        and "DIRECT" in normalized
        and "GROWTH" in normalized
    )


# ============================================================
# HDFC / MFAPI
# ============================================================

def mfapi_nav():
    last_error = None

    url = f"https://api.mfapi.in/mf/{HDFC_TOP_100_CODE}"

    for attempt in range(1, 4):

        try:
            print(
                f"MFAPI request attempt {attempt}/3: {url}"
            )

            response = http_get(url)
            response.raise_for_status()

            data = response.json()

            meta = data.get("meta", {})
            rows = data.get("data", [])

            if not rows:
                raise Exception(
                    "MFAPI returned no NAV data."
                )

            scheme_name = meta.get("scheme_name", "")

            print(
                f"MFAPI code {HDFC_TOP_100_CODE} returned: "
                f"{scheme_name}"
            )

            # HDFC Top 100 -> HDFC Large Cap Fund
            if not is_hdfc_name(scheme_name):
                raise Exception(
                    f"MFAPI returned unexpected scheme: "
                    f"{scheme_name}"
                )

            latest = rows[0]

            return {
                "scheme_code": HDFC_TOP_100_CODE,
                "scheme_name": scheme_name,
                "fund_house": meta.get("fund_house"),
                "scheme_category": meta.get(
                    "scheme_category"
                ),
                "nav": latest.get("nav"),
                "date": latest.get("date"),
                "source": "MFAPI",
            }

        except Exception as error:
            last_error = error

            print(
                f"MFAPI lookup attempt {attempt} failed: "
                f"{error!r}"
            )

            if attempt < 3:
                time.sleep(1)

    raise last_error or Exception(
        "MFAPI unavailable"
    )


def amfi_nav():
    """
    AMFI is used as an additional fallback.
    The parser searches by scheme name instead of assuming
    that the old scheme code is still present.
    """

    urls = [
        "https://www.amfiindia.com/spages/NAVAll.txt",
        "https://portal.amfiindia.com/spages/NAVAll.txt",
    ]

    last_error = None

    for attempt in range(1, 4):

        for url in urls:

            try:
                print(
                    f"AMFI NAV request attempt {attempt}/3: "
                    f"{url}"
                )

                response = http_get(url)
                response.raise_for_status()

                found = None

                for line in response.text.splitlines():

                    parts = [
                        x.strip()
                        for x in line.split(";")
                    ]

                    if len(parts) < 6:
                        continue

                    scheme_name = parts[3]

                    if is_hdfc_name(scheme_name):
                        found = {
                            "scheme_code": parts[0],
                            "isin1": parts[1],
                            "isin2": parts[2],
                            "scheme_name": parts[3],
                            "nav": parts[4],
                            "date": parts[5],
                            "source": "AMFI",
                            "fund_house": (
                                "HDFC Asset Management "
                                "Company Limited"
                            ),
                        }
                        break

                if not found:
                    raise Exception(
                        "HDFC Large Cap Fund / HDFC Top 100 "
                        "Direct Growth could not be identified "
                        "in AMFI data."
                    )

                print(
                    f"AMFI scheme found: "
                    f"{found['scheme_name']}"
                )

                return found

            except Exception as error:
                last_error = error
                print(
                    f"AMFI lookup failed: {error!r}"
                )

        if attempt < 3:
            time.sleep(1)

    raise last_error or Exception(
        "AMFI unavailable"
    )


def hdfc_nav():
    print("=" * 50)
    print(
        "Fetching HDFC Top 100 / HDFC Large Cap NAV"
    )
    print(
        f"Scheme Code: {HDFC_TOP_100_CODE}"
    )
    print("=" * 50)

    # MFAPI first because this is the working source.
    try:
        return mfapi_nav()

    except Exception as error:
        print(
            f"MFAPI HDFC lookup failed: {error!r}"
        )

    # AMFI fallback
    try:
        return amfi_nav()

    except Exception as error:
        print(
            f"AMFI HDFC lookup failed: {error!r}"
        )

    return None


# ============================================================
# YAHOO FINANCE
# ============================================================

def yahoo(symbol, suffix):
    symbol = symbol.upper()

    url = (
        "https://query1.finance.yahoo.com/"
        f"v8/finance/chart/{symbol}{suffix}"
    )

    response = http_get(
        url,
        params={
            "range": "1d",
            "interval": "1d",
        },
    )

    response.raise_for_status()

    chart = response.json().get("chart", {})
    result = chart.get("result")

    if not result:
        raise Exception(
            f"No Yahoo data for {symbol}{suffix}"
        )

    meta = result[0].get("meta", {})

    price = (
        meta.get("regularMarketPrice")
        or meta.get("previousClose")
    )

    previous = (
        meta.get("previousClose")
        or price
    )

    if price is None:
        raise Exception(
            f"No price for {symbol}"
        )

    price = float(price)
    previous = float(previous)

    change = price - previous

    percent_change = (
        change / previous * 100
        if previous
        else 0
    )

    return {
        "symbol": symbol,
        "name": (
            meta.get("longName")
            or meta.get("shortName")
            or symbol
        ),
        "exchange": meta.get(
            "exchange",
            "NSE" if suffix == ".NS" else "NASDAQ",
        ),
        "currency": meta.get(
            "currency",
            "INR" if suffix == ".NS" else "USD",
        ),
        "close": str(price),
        "previous_close": str(previous),
        "change": str(round(change, 4)),
        "percent_change": str(
            round(percent_change, 4)
        ),
        "open": meta.get(
            "regularMarketOpen"
        ),
        "high": meta.get(
            "regularMarketDayHigh"
        ),
        "low": meta.get(
            "regularMarketDayLow"
        ),
        "fifty_two_week": {
            "low": meta.get(
                "fiftyTwoWeekLow"
            ),
            "high": meta.get(
                "fiftyTwoWeekHigh"
            ),
        },
    }


# ============================================================
# TWELVE DATA
# ============================================================

def twelve(symbol, exchange=None):
    if not TWELVE_DATA_API_KEY:
        raise Exception(
            "Twelve Data API key is not configured."
        )

    params = {
        "symbol": symbol.upper(),
        "apikey": TWELVE_DATA_API_KEY,
    }

    # IMPORTANT:
    # exchange must be added to params.
    # Previous code accidentally replaced params.
    if exchange:
        params["exchange"] = exchange

    response = http_get(
        "https://api.twelvedata.com/quote",
        params=params,
    )

    if response.status_code == 404:
        raise Exception(
            "Twelve Data quote endpoint returned 404."
        )

    response.raise_for_status()

    data = response.json()

    if data.get("status") == "error":
        raise Exception(
            data.get(
                "message",
                "Twelve Data error",
            )
        )

    return data


# ============================================================
# STOCK QUOTE
# ============================================================

def quote(symbol):
    symbol = symbol.upper()

    # --------------------------------------------------------
    # Indian stocks
    # --------------------------------------------------------

    if symbol in INDIAN_NSE_SYMBOLS:

        try:
            print(
                f"Using Yahoo Finance NSE for: {symbol}"
            )

            return yahoo(symbol, ".NS")

        except Exception as error:
            print(
                f"Yahoo NSE failed: {error!r}"
            )

        try:
            print(
                f"Using Twelve Data NSE for: {symbol}"
            )

            return twelve(
                symbol,
                exchange="NSE",
            )

        except Exception as error:
            print(
                f"Twelve Data NSE failed: {error!r}"
            )

        raise Exception(
            f"Unable to retrieve Indian stock {symbol}"
        )

    # --------------------------------------------------------
    # US stocks
    # --------------------------------------------------------

    if symbol in US_SYMBOLS:

        try:
            print(
                f"Using Yahoo Finance US for: {symbol}"
            )

            return yahoo(symbol, "")

        except Exception as error:
            print(
                f"Yahoo US failed: {error!r}"
            )

        try:
            print(
                f"Using Twelve Data US for: {symbol}"
            )

            return twelve(symbol)

        except Exception as error:
            print(
                f"Twelve Data US failed: {error!r}"
            )

        raise Exception(
            f"Unable to retrieve US stock {symbol}"
        )

    # --------------------------------------------------------
    # Generic fallback
    # --------------------------------------------------------

    try:
        return yahoo(symbol, ".NS")
    except Exception:
        return twelve(symbol)


# ============================================================
# STOCK SYMBOL HELPERS
# ============================================================

def symbol_for(name):
    normalized = name.strip().upper()

    if normalized in COMPANY_SYMBOLS:
        return COMPANY_SYMBOLS[normalized]

    if normalized in COMPANY_SYMBOLS.values():
        return normalized

    return None


def stock_from_message(message):
    upper_message = message.upper()

    if (
        "ABOUT ME" in upper_message
        or "WHO AM I" in upper_message
        or "WHAT DO YOU KNOW ABOUT ME" in upper_message
    ):
        return None

    patterns = [
        r"\b([A-Z]{1,10})\s+PRICE\b",
        r"\bPRICE\s+OF\s+([A-Z]{1,10})\b",
        r"\bSTOCK\s+PRICE\s+OF\s+([A-Z]{1,10})\b",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            upper_message,
        )

        if match:

            symbol = match.group(1)

            if (
                symbol in COMPANY_SYMBOLS
                or symbol in COMPANY_SYMBOLS.values()
            ):
                return COMPANY_SYMBOLS.get(
                    symbol,
                    symbol,
                )

    for company, symbol in sorted(
        COMPANY_SYMBOLS.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    ):

        if re.search(
            rf"\b{re.escape(company)}\b",
            upper_message,
        ):
            return symbol

    return None


# ============================================================
# WATCHLIST
# ============================================================

def watch_action(text):
    upper_text = text.strip().upper()

    if upper_text in {
        "WATCHLIST",
        "MY WATCHLIST",
        "SHOW WATCHLIST",
        "SHOW MY WATCHLIST",
    }:
        return "show", None

    patterns = [
        (r"^ADD\s+(.+)$", "add"),
        (r"^FOLLOW\s+(.+)$", "add"),
        (r"^TRACK\s+(.+)$", "add"),
        (r"^WATCH\s+(.+)$", "add"),
        (r"^MONITOR\s+(.+)$", "add"),
        (r"^REMOVE\s+(.+)$", "remove"),
        (r"^DELETE\s+(.+)$", "remove"),
        (r"^UNFOLLOW\s+(.+)$", "remove"),
        (r"^UNWATCH\s+(.+)$", "remove"),
    ]

    for pattern, action in patterns:

        match = re.match(
            pattern,
            text.strip(),
            re.IGNORECASE,
        )

        if match:

            company = match.group(1).strip()

            company = re.sub(
                r"\s+TO\s+(MY\s+)?WATCHLIST$",
                "",
                company,
                flags=re.IGNORECASE,
            )

            return action, company

    return None, None


def add_watch(uid, symbol, name):
    connection = db()

    existing = connection.execute(
        """
        SELECT id
        FROM watchlist
        WHERE user_id=? AND symbol=?
        """,
        (str(uid), symbol),
    ).fetchone()

    if existing:

        connection.execute(
            """
            UPDATE watchlist
            SET company_name=?, enabled=1
            WHERE id=?
            """,
            (name, existing[0]),
        )

        action = "updated"

    else:

        connection.execute(
            """
            INSERT INTO watchlist(
                user_id,
                symbol,
                company_name,
                enabled
            )
            VALUES (?, ?, ?, 1)
            """,
            (str(uid), symbol, name),
        )

        action = "added"

    connection.commit()
    connection.close()

    return action


def remove_watch(uid, symbol):
    connection = db()

    deleted = connection.execute(
        """
        DELETE FROM watchlist
        WHERE user_id=? AND symbol=?
        """,
        (str(uid), symbol),
    ).rowcount

    connection.commit()
    connection.close()

    return deleted > 0


def get_watch(uid):
    connection = db()

    rows = connection.execute(
        """
        SELECT
            symbol,
            company_name,
            enabled,
            last_price
        FROM watchlist
        WHERE user_id=?
        ORDER BY id
        """,
        (str(uid),),
    ).fetchall()

    connection.close()

    return rows


def all_watch():
    connection = db()

    rows = connection.execute(
        """
        SELECT
            id,
            user_id,
            symbol,
            company_name,
            last_price
        FROM watchlist
        WHERE enabled=1
        """
    ).fetchall()

    connection.close()

    return rows


def set_price(item_id, price):
    connection = db()

    connection.execute(
        """
        UPDATE watchlist
        SET
            last_price=?,
            last_checked_at=CURRENT_TIMESTAMP
        WHERE id=?
        """,
        (price, item_id),
    )

    connection.commit()
    connection.close()


# ============================================================
# ONBOARDING
# ============================================================

ONBOARD = [
    (
        "name",
        "Welcome to Atlas! 👋\n\n"
        "What should I call you?\n\n"
        "Type skip to skip.",
    ),
    (
        "role",
        "What best describes your role?\n\n"
        "Example: Investor, Analyst, Student.\n\n"
        "Type skip to skip.",
    ),
    (
        "financial_interests",
        "What financial topics interest you most?\n\n"
        "Example: stocks, mutual funds, SIPs.\n\n"
        "Type skip to skip.",
    ),
    (
        "followed_companies",
        "Which companies or stocks do you follow?\n\n"
        "Example: TCS, Reliance, Apple.\n\n"
        "Type skip if none.",
    ),
    (
        "followed_sectors",
        "Which sectors or markets do you follow?\n\n"
        "Example: IT, banking, pharma.\n\n"
        "Type skip if none.",
    ),
    (
        "monitoring_topics",
        "What would you like Atlas to monitor?\n\n"
        "Example: earnings, filings, price moves.\n\n"
        "Type skip if none.",
    ),
    (
        "insight_preferences",
        "What type of insights are most useful?\n\n"
        "Example: news, earnings, ratings.\n\n"
        "Type skip if none.",
    ),
    (
        "briefing_preference",
        "When would you prefer a daily briefing?\n\n"
        "Example: morning, evening, 8 AM.\n\n"
        "Type skip if none.",
    ),
    (
        "custom_alerts",
        "Any custom alerts to track?\n\n"
        "Example: stock moving more than 5%.\n\n"
        "Type skip if none.",
    ),
]


# ============================================================
# PDF RAG
# ============================================================

pdfs = {}


def pdf_chunks(pages, size=3000, overlap=400):
    output = []

    for page in pages:

        text = page["text"]
        start = 0

        while start < len(text):

            end = start + size

            chunk = text[start:end].strip()

            if chunk:
                output.append(
                    {
                        "page": page["page"],
                        "text": chunk,
                    }
                )

            if end >= len(text):
                break

            start = end - overlap

    return output


async def pdf_answer(update, uid, message):

    if uid not in pdfs:
        return False

    query_words = set(
        re.findall(
            r"\b[a-zA-Z0-9]{3,}\b",
            message.lower(),
        )
    )

    scored = []

    for chunk in pdfs[uid]["chunks"]:

        words = set(
            re.findall(
                r"\b[a-zA-Z0-9]{3,}\b",
                chunk["text"].lower(),
            )
        )

        score = len(query_words & words)

        scored.append(
            (
                score,
                chunk,
            )
        )

    scored.sort(
        key=lambda item: item[0],
        reverse=True,
    )

    selected = [
        item[1]
        for item in scored[:6]
        if item[0] > 0
    ]

    if not selected:

        await update.message.reply_text(
            "This information is not available "
            "in the uploaded document."
        )

        return True

    context = "\n\n".join(
        f"[Page {chunk['page']}]\n{chunk['text']}"
        for chunk in selected
    )

    try:

        response = await asyncio.to_thread(
            groq_client.chat.completions.create,
            model=MODEL_NAME,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Answer only from the supplied "
                        "PDF context."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"DOCUMENT:\n{context}\n\n"
                        f"QUESTION:\n{message}\n\n"
                        "If unavailable say: "
                        "This information is not available "
                        "in the uploaded document."
                    ),
                },
            ],
            temperature=0.1,
            max_tokens=1000,
        )

        answer = (
            response.choices[0].message.content
            or "No answer available."
        )

        await update.message.reply_text(answer)

        save_message(
            uid,
            "assistant",
            answer,
        )

        return True

    except Exception as error:

        print(
            f"PDF AI error: {error!r}"
        )

        await update.message.reply_text(
            "I couldn't answer from the PDF right now."
        )

        return True


# ============================================================
# DOCUMENT HANDLER
# ============================================================

async def handle_document(update, context):

    uid = update.effective_user.id
    document = update.message.document

    filename = (
        document.file_name
        or "document.pdf"
    )

    if not filename.lower().endswith(".pdf"):

        await update.message.reply_text(
            "Please upload a PDF file."
        )

        return

    try:

        await update.message.reply_text(
            "📄 PDF received.\n"
            "Reading the document..."
        )

        file = await context.bot.get_file(
            document.file_id
        )

        os.makedirs(
            "documents",
            exist_ok=True,
        )

        safe_name = re.sub(
            r"[^A-Za-z0-9_.-]",
            "_",
            filename,
        )

        path = os.path.join(
            "documents",
            f"{uid}_{safe_name}",
        )

        await file.download_to_drive(path)

        reader = PdfReader(path)

        pages = []

        for index, page in enumerate(
            reader.pages,
            start=1,
        ):

            text = page.extract_text()

            if text and text.strip():

                pages.append(
                    {
                        "page": index,
                        "text": text.strip(),
                    }
                )

        pdfs[uid] = {
            "chunks": pdf_chunks(pages)
        }

        await update.message.reply_text(
            "✅ PDF processed successfully!\n\n"
            f"📄 {filename}\n"
            f"📑 Pages: {len(pages)}\n"
            f"📚 Sections: "
            f"{len(pdfs[uid]['chunks'])}\n\n"
            "Now ask me something about the PDF."
        )

    except Exception as error:

        print(
            f"PDF error: {error!r}"
        )

        await update.message.reply_text(
            "Sorry, I couldn't process this PDF."
        )


# ============================================================
# START
# ============================================================

async def start(update, context):

    uid = update.effective_user.id

    preferences = prefs(uid)

    if not preferences.get(
        "onboarding_completed"
    ):

        context.user_data[
            "onboarding_step"
        ] = 0

        await update.message.reply_text(
            "Hello! 👋\n\n"
            "I'm Atlas, your AI Financial Assistant.\n\n"
            "I'll ask a few short questions "
            "to personalize your experience."
        )

        await update.message.reply_text(
            ONBOARD[0][1]
        )

        return

    await update.message.reply_text(
        f"Welcome back, "
        f"{preferences.get('name') or 'there'}! 👋\n\n"
        "Examples:\n"
        "• TCS price\n"
        "• HDFC Top 100 NAV\n"
        "• Add TCS to my watchlist\n"
        "• Show my watchlist\n"
        "• What do you know about me?"
    )


# ============================================================
# WATCHLIST HANDLER
# ============================================================

async def handle_watch(update, context):

    action, company = watch_action(
        update.message.text
    )

    if not action:
        return False

    uid = update.effective_user.id

    # --------------------------------------------------------
    # SHOW
    # --------------------------------------------------------

    if action == "show":

        rows = get_watch(uid)

        if not rows:

            await update.message.reply_text(
                "⭐ Your watchlist is empty."
            )

            return True

        lines = []

        for symbol, name, enabled, price in rows:

            status = (
                "🟢 monitoring"
                if enabled
                else "⏸️ paused"
            )

            price_text = (
                f" | Last price: {price}"
                if price is not None
                else ""
            )

            lines.append(
                f"• {name} ({symbol}) — "
                f"{status}{price_text}"
            )

        await update.message.reply_text(
            "⭐ Your watchlist:\n\n"
            + "\n".join(lines)
        )

        return True

    # --------------------------------------------------------
    # SYMBOL
    # --------------------------------------------------------

    symbol = symbol_for(company)

    if not symbol:

        await update.message.reply_text(
            f"I couldn't identify "
            f"'{company}' as a stock."
        )

        return True

    # --------------------------------------------------------
    # REMOVE
    # --------------------------------------------------------

    if action == "remove":

        removed = remove_watch(
            uid,
            symbol,
        )

        if removed:

            await update.message.reply_text(
                f"🗑️ Removed {company} "
                f"({symbol}) from your watchlist."
            )

        else:

            await update.message.reply_text(
                f"{company} ({symbol}) "
                "is not in your watchlist."
            )

        return True

    # --------------------------------------------------------
    # ADD
    # --------------------------------------------------------

    name = company.title()

    try:

        quote_data = await asyncio.to_thread(
            quote,
            symbol,
        )

        name = (
            quote_data.get("name")
            or name
        )

    except Exception as error:

        print(
            f"Add quote lookup failed: "
            f"{error!r}"
        )

    add_watch(
        uid,
        symbol,
        name,
    )

    await update.message.reply_text(
        f"⭐ Added {name} ({symbol}) "
        "to your watchlist."
    )

    return True


# ============================================================
# PERSONAL MEMORY QUERY
# ============================================================

def is_personal_query(message):
    normalized = normalize(message)

    personal_phrases = {
        "WHAT DO YOU KNOW ABOUT ME",
        "WHAT DO YOU KNOW ABOUT ME?",
        "WHO AM I",
        "WHO AM I?",
        "TELL ME ABOUT ME",
        "TELL ME WHAT YOU KNOW ABOUT ME",
        "WHAT DO YOU REMEMBER ABOUT ME",
    }

    return normalized in {
        normalize(item)
        for item in personal_phrases
    }


# ============================================================
# MAIN MESSAGE HANDLER
# ============================================================

async def handle_message(update, context):

    if (
        not update.message
        or not update.message.text
    ):
        return

    message = update.message.text.strip()
    uid = update.effective_user.id

    # ========================================================
    # ONBOARDING
    # ========================================================

    if context.user_data.get(
        "onboarding_step"
    ) is not None:

        step = context.user_data[
            "onboarding_step"
        ]

        field = ONBOARD[step][0]

        value = (
            None
            if message.lower()
            in {"skip", "none", "no"}
            else message
        )

        update_prefs(
            uid,
            **{field: value},
        )

        save_message(
            uid,
            "user",
            message,
        )

        step += 1

        if step >= len(ONBOARD):

            update_prefs(
                uid,
                onboarding_completed=1,
            )

            context.user_data.pop(
                "onboarding_step",
                None,
            )

            await update.message.reply_text(
                "✅ Thanks! Your Atlas preferences "
                "are saved.\n\n"
                "You can now chat naturally."
            )

        else:

            context.user_data[
                "onboarding_step"
            ] = step

            await update.message.reply_text(
                ONBOARD[step][1]
            )

        return

    # ========================================================
    # WATCHLIST
    # ========================================================

    if await handle_watch(
        update,
        context,
    ):
        return

    # ========================================================
    # IMPORTANT:
    # PERSONAL MEMORY QUESTIONS MUST COME
    # BEFORE PDF RAG.
    #
    # This fixes:
    # "What do you know about me?"
    # returning:
    # "This information is not available
    #  in the uploaded document."
    # ========================================================

    personal_query = is_personal_query(
        message
    )

    # ========================================================
    # PDF QUESTIONS
    # ========================================================

    if not personal_query:

        if uid in pdfs:

            if await pdf_answer(
                update,
                uid,
                message,
            ):
                return

    # ========================================================
    # SAVE USER MESSAGE
    # ========================================================

    save_message(
        uid,
        "user",
        message,
    )

    try:

        mutual_fund = None
        stock = None

        # ====================================================
        # HDFC TOP 100 / LARGE CAP
        # ====================================================

        normalized_message = normalize(
            message
        )

        if (
            "HDFC TOP 100" in normalized_message
            or "HDFC TOP100" in normalized_message
            or "HDFC LARGE CAP" in normalized_message
        ):

            print(
                "Fetching HDFC Top 100 / "
                "HDFC Large Cap NAV..."
            )

            mutual_fund = await asyncio.to_thread(
                hdfc_nav
            )

        # ====================================================
        # STOCK
        # ====================================================

        if not mutual_fund:

            symbol = stock_from_message(
                message
            )

            if symbol:

                print(
                    f"Fetching stock: {symbol}"
                )

                try:

                    stock = await asyncio.to_thread(
                        quote,
                        symbol,
                    )

                except Exception as error:

                    print(
                        f"Stock lookup failed: "
                        f"{error!r}"
                    )

        # ====================================================
        # USER MEMORY
        # ====================================================

        preferences = prefs(uid)

        conversation_history = history(
            uid
        )

        history_text = "\n".join(
            f"{role.upper()}: {msg}"
            for role, msg
            in conversation_history
        )

        preference_text = "\n".join(
            f"{key}: {value}"
            for key, value
            in preferences.items()
            if key != "user_id"
            and value not in (None, "", 0)
        )

        # ====================================================
        # PERSONAL QUERY
        # ====================================================

        if personal_query:

            prompt = f"""
You are Atlas, a professional AI Financial Assistant.

The user is asking what you know about them.

Use ONLY the saved preferences and conversation
history provided below.

Do NOT invent personal information.

If a field is empty or missing, do not guess it.

Give a concise, friendly summary.

SAVED PREFERENCES:
{preference_text}

CONVERSATION HISTORY:
{history_text}

USER QUESTION:
{message}
"""

        # ====================================================
        # HDFC NAV
        # ====================================================

        elif mutual_fund:

            prompt = f"""
You are Atlas, a professional AI Financial Assistant.

User question:
{message}

LIVE MUTUAL FUND DATA:

Current scheme name:
{mutual_fund.get("scheme_name")}

Former name:
HDFC Top 100 Fund

Current name:
HDFC Large Cap Fund

Scheme code:
{mutual_fund.get("scheme_code")}

NAV:
{mutual_fund.get("nav")}

NAV date:
{mutual_fund.get("date")}

Fund house:
{mutual_fund.get("fund_house")
or "HDFC Asset Management Company Limited"}

Source:
{mutual_fund.get("source")}

IMPORTANT RULES:

1. HDFC Top 100 Fund is now known as
   HDFC Large Cap Fund.

2. Never substitute HDFC Bank.

3. Never substitute another mutual fund.

4. Answer ONLY from the supplied live data.

5. If the user asks for NAV, clearly provide
   the NAV and date.

6. Do not invent information.
"""

        # ====================================================
        # STOCK
        # ====================================================

        elif stock:

            prompt = f"""
You are Atlas, a professional AI Financial Assistant.

User question:
{message}

LIVE STOCK DATA:

Company:
{stock.get("name")}

Symbol:
{stock.get("symbol")}

Exchange:
{stock.get("exchange")}

Currency:
{stock.get("currency")}

Current Price:
{stock.get("close")}

Previous Close:
{stock.get("previous_close")}

Change:
{stock.get("change")}

Percent Change:
{stock.get("percent_change")}

Open:
{stock.get("open")}

High:
{stock.get("high")}

Low:
{stock.get("low")}

52 Week Low:
{stock.get("fifty_two_week", {}).get("low")}

52 Week High:
{stock.get("fifty_two_week", {}).get("high")}

Answer ONLY from supplied data.

Do not invent values.

Do not guarantee returns.

Do not provide investment guarantees.
"""

        # ====================================================
        # GENERAL CHAT
        # ====================================================

        else:

            prompt = f"""
You are Atlas, a professional AI Financial Assistant.

USER PREFERENCES:
{preference_text}

CONVERSATION HISTORY:
{history_text}

USER QUESTION:
{message}

Answer clearly and concisely.

Do not invent facts.

Do not treat ordinary words as stock tickers.

If a requested fund NAV cannot be fetched,
say that clearly.

Never substitute one mutual fund for another.
"""

        # ====================================================
        # GROQ
        # ====================================================

        response = await asyncio.to_thread(
            groq_client.chat.completions.create,
            model=MODEL_NAME,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are Atlas, a professional "
                        "AI Financial Assistant."
                    ),
                },
                {
                    "role": "user",
                    "content": prompt,
                },
            ],
            temperature=0.2,
            max_tokens=1000,
        )

        answer = (
            response.choices[0].message.content
            or "I couldn't generate a response."
        )

        await update.message.reply_text(
            answer
        )

        save_message(
            uid,
            "assistant",
            answer,
        )

    except Exception as error:

        print(
            f"MAIN ERROR: {error!r}"
        )

        await update.message.reply_text(
            "Sorry, I couldn't process "
            "your request right now."
        )


# ============================================================
# WATCHLIST MONITOR
# ============================================================

async def monitor(application):

    print(
        "Watchlist monitor started"
    )

    while True:

        try:

            watch_items = all_watch()

            for (
                item_id,
                uid,
                symbol,
                name,
                last_price,
            ) in watch_items:

                try:

                    quote_data = (
                        await asyncio.to_thread(
                            quote,
                            symbol,
                        )
                    )

                    current = quote_data.get(
                        "close"
                    )

                    if current in (
                        None,
                        "",
                    ):
                        continue

                    current = float(current)

                    # First check
                    if (
                        last_price is None
                        or float(last_price) == 0
                    ):

                        set_price(
                            item_id,
                            current,
                        )

                        continue

                    old_price = float(
                        last_price
                    )

                    movement = (
                        (current - old_price)
                        / old_price
                        * 100
                    )

                    # 5% alert
                    if abs(movement) >= 5:

                        direction = (
                            "up"
                            if movement > 0
                            else "down"
                        )

                        emoji = (
                            "📈"
                            if movement > 0
                            else "📉"
                        )

                        await application.bot.send_message(
                            chat_id=int(uid),
                            text=(
                                f"{emoji} Watchlist alert\n\n"
                                f"{name} ({symbol}) "
                                f"moved "
                                f"{abs(movement):.2f}% "
                                f"{direction}.\n\n"
                                f"Current price: "
                                f"{current}\n\n"
                                "This is a market-data "
                                "alert, not investment advice."
                            ),
                        )

                    set_price(
                        item_id,
                        current,
                    )

                except Exception as error:

                    print(
                        f"Watchlist check failed "
                        f"for {symbol}: {error!r}"
                    )

        except Exception as error:

            print(
                f"Watchlist monitor error: "
                f"{error!r}"
            )

        # Every 15 minutes
        await asyncio.sleep(900)


# ============================================================
# TELEGRAM LIFECYCLE
# ============================================================

async def post_init(application):

    application.bot_data[
        "monitor_task"
    ] = asyncio.create_task(
        monitor(application)
    )


async def post_shutdown(application):

    task = application.bot_data.get(
        "monitor_task"
    )

    if task and not task.done():

        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            pass


async def error_handler(update, context):

    print(
        f"Telegram error: "
        f"{context.error!r}"
    )


# ============================================================
# MAIN
# ============================================================

def main():

    init_database()

    request = HTTPXRequest(
        connect_timeout=30,
        read_timeout=60,
        write_timeout=60,
        pool_timeout=30,
    )

    application = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .request(request)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    # /start
    application.add_handler(
        CommandHandler(
            "start",
            start,
        )
    )

    # PDF
    application.add_handler(
        MessageHandler(
            filters.Document.PDF,
            handle_document,
        )
    )

    # Text
    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message,
        )
    )

    application.add_error_handler(
        error_handler
    )

    print("=" * 50)
    print(
        "Atlas AI Financial Bot is running..."
    )
    print("=" * 50)

    print(
        "HDFC Top 100 -> "
        "HDFC Large Cap Fund"
    )

    print(
        f"MFAPI code: {HDFC_TOP_100_CODE}"
    )

    print(
        "Yahoo Finance NSE + US"
    )

    print(
        "Twelve Data fallback"
    )

    print(
        "Groq + SQLite + PDF RAG + Watchlist"
    )

    print("=" * 50)

    application.run_polling(
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
    )


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    main()