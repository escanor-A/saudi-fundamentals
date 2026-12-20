#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
saudi_fundamentals.py
أداة صغيرة تجيب البيانات الأساسية لأي سهم من Yahoo Finance:
السعر الحالي، EPS (TTM)، التوزيعات السنوية، عائد التوزيعات،
مكرر الربحية P/E (TTM)، وصافي الربح (آخر سنة مالية).

الاستخدام:
    python3 saudi_fundamentals.py                    # الافتراضي 2222.SR (أرامكو)
    python3 saudi_fundamentals.py AAPL
    python3 saudi_fundamentals.py 2222.SR AAPL --csv out.csv
    python3 saudi_fundamentals.py 1120.SR --verbose

المصدر: Yahoo Finance. الأرقام ممكن تكون متأخرة أو مش محدّثة،
ومش نصيحة استثمارية.
"""

from __future__ import annotations

import argparse
import csv
import http.cookiejar
import json
import sys
import urllib.parse
import urllib.request

NOT_AVAILABLE = "غير متاح"
DEFAULT_SYMBOL = "2222.SR"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
TIMEOUT = 20


# --------------------------------------------------------------------------
# أدوات صغيرة
# --------------------------------------------------------------------------
def num(value):
    """يرجّع float أو None. بيرفض None و NaN والنصوص اللي مش رقم."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return f


def first_num(*values):
    """أول قيمة رقمية موجودة."""
    for value in values:
        f = num(value)
        if f is not None:
            return f
    return None


def get_json(url, opener=None):
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "application/json"}
    )
    if opener is not None:
        resp = opener.open(req, timeout=TIMEOUT)
    else:
        resp = urllib.request.urlopen(req, timeout=TIMEOUT)
    with resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def human(value):
    """348,042,000,000  ->  348.04B"""
    if value is None:
        return NOT_AVAILABLE
    a = abs(value)
    for unit, div in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if a >= div:
            return f"{value / div:,.2f}{unit}"
    return f"{value:,.2f}"


# --------------------------------------------------------------------------
# المصدر الأول: مكتبة yfinance
# --------------------------------------------------------------------------
def net_income_from_statement(ticker):
    """صافي الربح من قائمة الدخل، آخر سنة مالية متاحة."""
    try:
        stmt = ticker.income_stmt
    except Exception:
        return None, None
    if stmt is None or getattr(stmt, "empty", True):
        return None, None

    for row in (
        "Net Income",
        "Net Income Common Stockholders",
        "Net Income From Continuing Operation Net Minority Interest",
    ):
        if row in stmt.index:
            series = stmt.loc[row].dropna()
            if not series.empty:
                value = num(series.iloc[0])
                period = str(series.index[0])[:10]
                if value is not None:
                    return value, period
    return None, None


def from_yfinance(symbol, notes):
    """يقرا من yfinance. لو فشل بيرجّع قاموس فاضي والباقي على الـ API المباشر."""
    try:
        import yfinance as yf
    except ImportError:
        notes.append("yfinance مش متسطبة، هنقرا من الـ API المباشر")
        return {}

    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info or {}
    except Exception as exc:
        notes.append(f"yfinance فشلت ({type(exc).__name__})")
        return {}

    if not info:
        notes.append("yfinance رجّعت بيانات فاضية")
        return {}

    net_income, net_income_period = net_income_from_statement(ticker)

    return {
        "name": info.get("longName") or info.get("shortName"),
        "currency": info.get("currency") or info.get("financialCurrency"),
        "price": first_num(info.get("currentPrice"), info.get("regularMarketPrice")),
        "eps_ttm": num(info.get("trailingEps")),
        "dividend_rate": first_num(
            info.get("dividendRate"),
            info.get("trailingAnnualDividendRate"),
            info.get("lastDividendValue"),
        ),
        "dividend_yield_raw": num(info.get("dividendYield")),
        "pe_ttm": num(info.get("trailingPE")),
        "net_income": net_income,
        "net_income_period": net_income_period,
    }


# --------------------------------------------------------------------------
# المصدر التاني: استدعاء مباشر لـ Yahoo (بدون yfinance)
# --------------------------------------------------------------------------
def yahoo_session():
    """كوكي + crumb، لأن quoteSummary بيرفض الطلب من غيرهم."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    try:
        # بيرجع 404 بس بيحط الكوكي اللي محتاجينها
        opener.open(
            urllib.request.Request("https://fc.yahoo.com", headers={"User-Agent": UA}),
            timeout=TIMEOUT,
        )
    except Exception:
        pass
    crumb = opener.open(
        urllib.request.Request(
            "https://query1.finance.yahoo.com/v1/test/getcrumb",
            headers={"User-Agent": UA},
        ),
        timeout=TIMEOUT,
    ).read().decode().strip()
    return opener, crumb


def timeseries_latest(payload, kind):
    """أحدث قيمة لنوع معيّن من fundamentals-timeseries."""
    for result in payload.get("timeseries", {}).get("result", []) or []:
        if kind not in (result.get("meta", {}).get("type") or []):
            continue
        best_value, best_date = None, None
        for row in result.get(kind) or []:
            if not row:
                continue
            value = num((row.get("reportedValue") or {}).get("raw"))
            if value is None:
                continue
            as_of = row.get("asOfDate") or ""
            if best_value is None or as_of > (best_date or ""):
                best_value, best_date = value, as_of
        if best_value is not None:
            return best_value, best_date
    return None, None


def quote_summary_module(symbol, opener, crumb, module):
    url = (
        "https://query1.finance.yahoo.com/v10/finance/quoteSummary/"
        f"{urllib.parse.quote(symbol)}?modules={module}&crumb={urllib.parse.quote(crumb)}"
    )
    payload = get_json(url, opener=opener)
    result = (payload.get("quoteSummary") or {}).get("result") or []
    if not result:
        return {}
    return result[0].get(module) or {}


def from_yahoo_raw(symbol, notes):
    """الخطة البديلة: نفس الأرقام من endpoints ياهو مباشرة."""
    out = {}

    # 1) السعر والاسم والعملة
    try:
        chart = get_json(
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.parse.quote(symbol)}?range=1d&interval=1d"
        )
        meta = chart["chart"]["result"][0]["meta"]
        out["price"] = num(meta.get("regularMarketPrice"))
        out["currency"] = meta.get("currency")
        out["name"] = meta.get("longName") or meta.get("shortName")
    except Exception as exc:
        notes.append(f"chart فشل ({type(exc).__name__})")

    # 2) القوائم المالية و EPS والتوزيعات (مش محتاج crumb)
    try:
        ts_url = (
            "https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/"
            f"timeseries/{urllib.parse.quote(symbol)}?symbol={urllib.parse.quote(symbol)}"
            "&type=annualNetIncome,trailingNetIncome,trailingEps,"
            "trailingDividendPerShare,annualDividendPerShare"
            "&period1=1262304000&period2=2000000000"
        )
        ts = get_json(ts_url)

        net_income, period = timeseries_latest(ts, "annualNetIncome")
        if net_income is None:
            net_income, period = timeseries_latest(ts, "trailingNetIncome")
            period = f"TTM {period}" if period else period
        out["net_income"], out["net_income_period"] = net_income, period

        out["eps_ttm"], _ = timeseries_latest(ts, "trailingEps")
        dividend, _ = timeseries_latest(ts, "trailingDividendPerShare")
        if dividend is None:
            dividend, _ = timeseries_latest(ts, "annualDividendPerShare")
        out["dividend_rate"] = dividend
    except Exception as exc:
        notes.append(f"fundamentals-timeseries فشل ({type(exc).__name__})")

    # 3) P/E وعائد التوزيعات من quoteSummary (محتاج crumb)
    try:
        opener, crumb = yahoo_session()
        stats = quote_summary_module(symbol, opener, crumb, "defaultKeyStatistics")
        summary = quote_summary_module(symbol, opener, crumb, "summaryDetail")

        out["eps_ttm"] = out.get("eps_ttm") or num(
            (stats.get("trailingEps") or {}).get("raw")
        )
        out["pe_ttm"] = first_num(
            (summary.get("trailingPE") or {}).get("raw"),
            (stats.get("trailingPE") or {}).get("raw"),
        )
        out["dividend_rate"] = out.get("dividend_rate") or first_num(
            (summary.get("dividendRate") or {}).get("raw"),
            (summary.get("trailingAnnualDividendRate") or {}).get("raw"),
        )
        out["dividend_yield_raw"] = first_num(
            (summary.get("dividendYield") or {}).get("raw"),
            (summary.get("trailingAnnualDividendYield") or {}).get("raw"),
        )
        if out.get("net_income") is None:
            out["net_income"] = num(
                (stats.get("netIncomeToCommon") or {}).get("raw")
            )
            out["net_income_period"] = "TTM"
    except Exception as exc:
        notes.append(f"quoteSummary فشل ({type(exc).__name__})")

    return out


# --------------------------------------------------------------------------
# تجميع السجل
# --------------------------------------------------------------------------
def build_record(symbol, verbose=False):
    notes = []
    data = from_yfinance(symbol, notes)
    primary_ok = bool(data) and data.get("price") is not None

    raw = from_yahoo_raw(symbol, notes) if not primary_ok else {}

    def pick(key):
        value = data.get(key)
        if value is None:
            value = raw.get(key)
        return value

    name = pick("name")
    currency = pick("currency")
    price = pick("price")
    eps_ttm = pick("eps_ttm")
    dividend_rate = pick("dividend_rate")
    pe_ttm = pick("pe_ttm")
    net_income = pick("net_income")
    net_income_period = pick("net_income_period")

    # عائد التوزيعات: ياهو أحيانًا بيرجّعه كسر (0.052) وأحيانًا نسبة (5.2)
    yield_raw = first_num(data.get("dividend_yield_raw"), raw.get("dividend_yield_raw"))
    dividend_yield = None
    if yield_raw is not None:
        computed = None
        if dividend_rate and price:
            computed = dividend_rate / price * 100
        if yield_raw <= 1.0 and (computed is None or computed > 1.5):
            dividend_yield = yield_raw * 100
        else:
            dividend_yield = yield_raw
    elif dividend_rate and price:
        dividend_yield = dividend_rate / price * 100
        notes.append("عائد التوزيعات محسوب من التوزيع ÷ السعر")

    # لو مفيش P/E بس فيه سعر و EPS نحسبه
    if pe_ttm is None and price and eps_ttm and eps_ttm > 0:
        pe_ttm = price / eps_ttm
        notes.append("P/E محسوب من السعر ÷ EPS")

    record = {
        "symbol": symbol.upper(),
        "name": name,
        "currency": currency,
        "price": price,
        "eps_ttm": eps_ttm,
        "dividend_rate": dividend_rate,
        "dividend_yield": dividend_yield,
        "pe_ttm": pe_ttm,
        "net_income": net_income,
        "net_income_period": net_income_period,
        "notes": notes,
    }
    if verbose:
        record["source"] = "yfinance" if primary_ok else "Yahoo API مباشر"
    return record


# --------------------------------------------------------------------------
# العرض
# --------------------------------------------------------------------------
def fmt(value, digits=2, suffix=""):
    if value is None:
        return NOT_AVAILABLE
    return f"{value:,.{digits}f}{suffix}"


def print_table(record):
    currency = record["currency"] or ""
    name = record["name"] or ""
    title = record["symbol"] + (f"  —  {name}" if name else "")

    net_income_label = "Net income"
    if record["net_income_period"]:
        net_income_label += f" ({record['net_income_period']})"

    rows = [
        ("Price", fmt(record["price"], 2, f" {currency}".rstrip())),
        ("EPS (TTM)", fmt(record["eps_ttm"])),
        ("Dividend (annual)", fmt(record["dividend_rate"], 2, f" {currency}".rstrip())),
        ("Dividend yield", fmt(record["dividend_yield"], 2, "%")),
        ("P/E (TTM)", fmt(record["pe_ttm"])),
        (
            net_income_label,
            human(record["net_income"])
            + (f" {currency}" if record["net_income"] is not None and currency else ""),
        ),
    ]

    width = max(len(label) for label, _ in rows)
    line = "=" * (width + 34)

    print()
    print(line)
    print(f" {title}")
    print(line)
    for label, value in rows:
        print(f"  {label:<{width}}   {value}")
    print(line)

    for note in record["notes"]:
        print(f"  ملاحظة: {note}")
    print("  المصدر: Yahoo Finance — الأرقام ممكن تكون متأخرة أو مش محدّثة.")
    print()


def to_csv_row(record):
    return {
        "symbol": record["symbol"],
        "name": record["name"] or "",
        "currency": record["currency"] or "",
        "price": record["price"] if record["price"] is not None else "",
        "eps_ttm": record["eps_ttm"] if record["eps_ttm"] is not None else "",
        "dividend_annual": record["dividend_rate"]
        if record["dividend_rate"] is not None
        else "",
        "dividend_yield_pct": record["dividend_yield"]
        if record["dividend_yield"] is not None
        else "",
        "pe_ttm": record["pe_ttm"] if record["pe_ttm"] is not None else "",
        "net_income": record["net_income"] if record["net_income"] is not None else "",
        "net_income_period": record["net_income_period"] or "",
    }


def write_csv(records, path):
    rows = [to_csv_row(r) for r in records]
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"اتحفظ في: {path}")


# --------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="البيانات الأساسية لأي سهم من Yahoo Finance",
    )
    parser.add_argument(
        "symbols",
        nargs="*",
        help=f"رموز الأسهم (الافتراضي {DEFAULT_SYMBOL})",
    )
    parser.add_argument("--csv", metavar="PATH", help="حفظ النتايج في ملف CSV")
    parser.add_argument("--json", action="store_true", help="طبع JSON بدل الجدول")
    parser.add_argument("--verbose", action="store_true", help="بيّن مصدر البيانات")
    args = parser.parse_args(argv)

    symbols = args.symbols or [DEFAULT_SYMBOL]
    records = [build_record(symbol, verbose=args.verbose) for symbol in symbols]

    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
    else:
        for record in records:
            print_table(record)

    if args.csv:
        write_csv(records, args.csv)

    # لو مفيش ولا رقم رجع، ده فشل حقيقي
    if all(r["price"] is None and r["eps_ttm"] is None for r in records):
        print("مفيش بيانات رجعت من Yahoo — يمكن الرمز غلط أو الاتصال بالنت واقف.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
