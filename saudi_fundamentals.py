#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
saudi_fundamentals.py
أداة صغيرة تجيب البيانات الأساسية لأي سهم من Yahoo Finance:
السعر الحالي، التغير اليومي (بالرقم والنسبة)، EPS (TTM)، عائد الأرباح،
التوزيعات السنوية، عائد التوزيعات، مكرر الربحية P/E (TTM)،
وصافي الربح (آخر سنة مالية)، ونطاق سعر عادل بمكرر ربحية
وبعائد توزيعات تختاره أنت (تقدير، مش قيمة حقيقية).

الاستخدام:
    python3 saudi_fundamentals.py                    # الافتراضي 2222.SR (أرامكو)
    python3 saudi_fundamentals.py AAPL
    python3 saudi_fundamentals.py 2222.SR AAPL --csv out.csv
    python3 saudi_fundamentals.py 1120.SR --verbose
    python3 saudi_fundamentals.py '^TASI.SR'            # مؤشر تداول
    python3 saudi_fundamentals.py 2222.SR --pe-min 12 --pe-max 15
    python3 saudi_fundamentals.py 2222.SR --yield-min 4 --yield-max 5

المصدر: Yahoo Finance. الأرقام ممكن تكون متأخرة أو مش محدّثة،
ومش نصيحة استثمارية.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import http.cookiejar
import json
import os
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
# افتراضات التقييم الافتراضية: مكرر الربحية وعائد التوزيعات المطلوب (بالنسبة المئوية)
DEFAULT_PE_RANGE = (14.0, 16.0)
DEFAULT_YIELD_RANGE = (4.5, 5.5)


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
        "market_cap": num(info.get("marketCap")),
        "prev_close": first_num(
            info.get("previousClose"),
            info.get("regularMarketPreviousClose"),
        ),
        "change": num(info.get("regularMarketChange")),
        "change_pct": num(info.get("regularMarketChangePercent")),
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


def chart_snapshot(symbol, notes=None):
    """السعر والتغير اليومي وإغلاق الجلسة السابقة من endpoint الشارت.

    بيرجّع قاموس (ممكن يكون فاضي لو الطلب فشل). التغير بيُحسب من
    السعر − إغلاق الجلسة السابقة لو ياهو مارجّعش الحقل جاهز.
    """
    try:
        chart = get_json(
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.parse.quote(symbol)}?range=1d&interval=1d"
        )
        meta = chart["chart"]["result"][0]["meta"]
    except Exception as exc:
        if notes is not None:
            notes.append(f"chart فشل ({type(exc).__name__})")
        return {}

    price = num(meta.get("regularMarketPrice"))
    prev_close = first_num(meta.get("previousClose"), meta.get("chartPreviousClose"))
    change = num(meta.get("regularMarketChange"))
    change_pct = num(meta.get("regularMarketChangePercent"))
    if change is None and price is not None and prev_close is not None:
        change = price - prev_close
    if change_pct is None and change is not None and prev_close:
        change_pct = change / prev_close * 100
    if change is not None:
        change = round(change, 4)
    if change_pct is not None:
        change_pct = round(change_pct, 4)

    return {
        "price": price,
        "currency": meta.get("currency"),
        "name": meta.get("longName") or meta.get("shortName"),
        "prev_close": prev_close,
        "change": change,
        "change_pct": change_pct,
    }


def from_yahoo_raw(symbol, notes):
    """الخطة البديلة: نفس الأرقام من endpoints ياهو مباشرة."""
    out = {}

    # 1) السعر والتغير اليومي والاسم والعملة
    out.update(chart_snapshot(symbol, notes))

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
        price_module = quote_summary_module(symbol, opener, crumb, "price")

        out["market_cap"] = num((price_module.get("marketCap") or {}).get("raw"))
        if out.get("prev_close") is None:
            out["prev_close"] = num(
                (price_module.get("regularMarketPreviousClose") or {}).get("raw")
            )
        if out.get("change") is None:
            out["change"] = num(
                (price_module.get("regularMarketChange") or {}).get("raw")
            )
        if out.get("change_pct") is None:
            out["change_pct"] = num(
                (price_module.get("regularMarketChangePercent") or {}).get("raw")
            )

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
            fallback_income = num(
                (stats.get("netIncomeToCommon") or {}).get("raw")
            )
            if fallback_income is not None:
                out["net_income"] = fallback_income
                out["net_income_period"] = "TTM"
    except Exception as exc:
        notes.append(f"quoteSummary فشل ({type(exc).__name__})")

    return out


# --------------------------------------------------------------------------
# تجميع السجل
# --------------------------------------------------------------------------
def fair_value_ranges(eps, dividend, pe_range, yield_range):
    """نطاق سعر عادل من المكرر ومن التوزيعات.

    من المكرر: السعر = EPS × المكرر (أدنى … أعلى).
    من التوزيعات: السعر = التوزيع ÷ العائد المطلوب؛ العائد الأعلى بيدي سعر أقل.
    بيرجّع (pe_low, pe_high, div_low, div_high)، وأي نطاق مش ممكن يبقى None.
    """
    pe_low = pe_high = None
    if eps is not None and eps > 0:
        pe_low = round(eps * pe_range[0], 4)
        pe_high = round(eps * pe_range[1], 4)

    div_low = div_high = None
    if dividend is not None and dividend > 0:
        div_low = round(dividend / (yield_range[1] / 100), 4)
        div_high = round(dividend / (yield_range[0] / 100), 4)

    return pe_low, pe_high, div_low, div_high


def build_record(
    symbol,
    verbose=False,
    pe_range=DEFAULT_PE_RANGE,
    yield_range=DEFAULT_YIELD_RANGE,
):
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
    prev_close = pick("prev_close")
    change = pick("change")
    change_pct = pick("change_pct")
    market_cap = pick("market_cap")

    # التغير اليومي: لو yfinance مارجّعتهوش، نجيبه من الشارت
    if change is None or change_pct is None:
        snapshot = chart_snapshot(symbol, notes)
        if price is None:
            price = snapshot.get("price")
        if prev_close is None:
            prev_close = snapshot.get("prev_close")
        if change is None:
            change = snapshot.get("change")
        if change_pct is None:
            change_pct = snapshot.get("change_pct")

    if change is None and price is not None and prev_close is not None:
        change = price - prev_close
        notes.append("التغير محسوب من السعر − إغلاق الجلسة السابقة")
    if change_pct is None and change is not None and prev_close:
        change_pct = change / prev_close * 100
    if change is not None:
        change = round(change, 4)
    if change_pct is not None:
        change_pct = round(change_pct, 4)

    # لو yfinance رجّعت حقول ناقصة، نكمّلها من الـ API المباشر
    if primary_ok and any(
        value is None for value in (eps_ttm, dividend_rate, pe_ttm, market_cap)
    ):
        supplement = from_yahoo_raw(symbol, notes)
        if eps_ttm is None:
            eps_ttm = supplement.get("eps_ttm")
        if dividend_rate is None:
            dividend_rate = supplement.get("dividend_rate")
        if pe_ttm is None:
            pe_ttm = supplement.get("pe_ttm")
        if market_cap is None:
            market_cap = supplement.get("market_cap")

    # عائد التوزيعات = التوزيع ÷ السعر × 100
    dividend_yield = None
    if dividend_rate is not None and price:
        dividend_yield = round(dividend_rate / price * 100, 4)
    else:
        yield_raw = first_num(
            data.get("dividend_yield_raw"), raw.get("dividend_yield_raw")
        )
        if yield_raw is not None:
            # ياهو أحيانًا بيرجّعه كسر (0.052) وأحيانًا نسبة (5.2)
            dividend_yield = yield_raw * 100 if yield_raw <= 1.0 else yield_raw
            notes.append(
                "عائد التوزيعات من ياهو مباشرة، مش محسوب (التوزيع أو السعر ناقص)"
            )

    # عائد الأرباح = EPS ÷ السعر × 100
    earnings_yield = None
    if eps_ttm is not None and price:
        earnings_yield = round(eps_ttm / price * 100, 4)

    # لو مفيش P/E بس فيه سعر و EPS نحسبه
    if pe_ttm is None and price and eps_ttm and eps_ttm > 0:
        pe_ttm = round(price / eps_ttm, 4)
        notes.append("P/E محسوب من السعر ÷ EPS")

    # نطاق السعر العادل (تقدير من افتراضات المستخدم، مش قيمة حقيقية)
    pe_low, pe_high, div_low, div_high = fair_value_ranges(
        eps_ttm, dividend_rate, pe_range, yield_range
    )

    notes = list(dict.fromkeys(notes))  # من غير تكرار

    record = {
        "symbol": symbol.upper(),
        "name": name,
        "currency": currency,
        "price": price,
        "prev_close": prev_close,
        "change": change,
        "change_pct": change_pct,
        "eps_ttm": eps_ttm,
        "earnings_yield": earnings_yield,
        "dividend_rate": dividend_rate,
        "dividend_yield": dividend_yield,
        "pe_ttm": pe_ttm,
        "market_cap": market_cap,
        "net_income": net_income,
        "net_income_period": net_income_period,
        "fair_pe_low": pe_low,
        "fair_pe_high": pe_high,
        "fair_div_low": div_low,
        "fair_div_high": div_high,
        "assumptions": {
            "pe_min": pe_range[0],
            "pe_max": pe_range[1],
            "yield_min": yield_range[0],
            "yield_max": yield_range[1],
        },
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


def signed(value, digits=2, suffix=""):
    """زي fmt بس بيحط + قدام الموجب. الصفر من غير إشارة."""
    if value is None:
        return None
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,.{digits}f}{suffix}"


def fmt_change(change, change_pct, currency=""):
    """التغير اليومي: الرقم والنسبة، أو «غير متاح» لو الاتنين ناقصين."""
    number = signed(change, 2, f" {currency}".rstrip())
    percent = signed(change_pct, 2, "%")
    if number is None and percent is None:
        return NOT_AVAILABLE
    if number is None:
        return f"({percent})"
    if percent is None:
        return number
    return f"{number} ({percent})"


def fmt_range(low, high, currency=""):
    """26.04 - 29.76 SAR، أو «غير متاح» لو النطاق مش ممكن."""
    if low is None or high is None:
        return NOT_AVAILABLE
    suffix = f" {currency}".rstrip()
    return f"{low:,.2f} - {high:,.2f}{suffix}"


def range_position(price, low, high):
    """مكان السعر الحالي من النطاق: جوّاه ولا فوقه ولا تحته وبكام في المية."""
    if price is None or low is None or high is None:
        return ""
    if price < low:
        return f"below range by {(low - price) / low * 100:.2f}%"
    if price > high:
        return f"above range by {(price - high) / high * 100:.2f}%"
    return "inside range"


def print_table(record):
    currency = record["currency"] or ""
    name = record["name"] or ""
    title = record["symbol"] + (f"  —  {name}" if name else "")

    # المؤشر مش بيتداول بعملة، تغيره بالنقاط
    change_currency = "" if record["symbol"].startswith("^") else currency

    net_income_label = "Net income"
    if record["net_income_period"]:
        net_income_label += f" ({record['net_income_period']})"

    rows = [
        ("Price", fmt(record["price"], 2, f" {currency}".rstrip())),
        (
            "Change (1d)",
            fmt_change(record["change"], record["change_pct"], change_currency),
        ),
        ("EPS (TTM)", fmt(record["eps_ttm"])),
        ("Earnings yield", fmt(record["earnings_yield"], 2, "%")),
        ("Dividend (annual)", fmt(record["dividend_rate"], 2, f" {currency}".rstrip())),
        ("Dividend yield", fmt(record["dividend_yield"], 2, "%")),
        ("P/E (TTM)", fmt(record["pe_ttm"])),
        (
            "Market cap",
            human(record["market_cap"])
            + (
                f" {currency}"
                if record["market_cap"] is not None and currency
                else ""
            ),
        ),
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

    assumptions = record["assumptions"]
    fair_rows = [
        (
            "Current price",
            fmt(record["price"], 2, f" {currency}".rstrip()),
            "",
        ),
        (
            f"From P/E {assumptions['pe_min']:g}-{assumptions['pe_max']:g}x",
            fmt_range(record["fair_pe_low"], record["fair_pe_high"], currency),
            range_position(
                record["price"], record["fair_pe_low"], record["fair_pe_high"]
            ),
        ),
        (
            "From dividend "
            f"{assumptions['yield_min']:g}%-{assumptions['yield_max']:g}%",
            fmt_range(record["fair_div_low"], record["fair_div_high"], currency),
            range_position(
                record["price"], record["fair_div_low"], record["fair_div_high"]
            ),
        ),
    ]

    fair_width = max([width] + [len(label) for label, _, _ in fair_rows])

    print("  Fair value (تقدير من افتراضاتك، مش قيمة حقيقية):")
    for label, value, where in fair_rows:
        line_text = f"  {label:<{fair_width}}   {value}"
        if where:
            line_text += f"   ({where})"
        print(line_text)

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
        "change": record["change"] if record["change"] is not None else "",
        "change_pct": record["change_pct"]
        if record["change_pct"] is not None
        else "",
        "eps_ttm": record["eps_ttm"] if record["eps_ttm"] is not None else "",
        "earnings_yield_pct": record["earnings_yield"]
        if record["earnings_yield"] is not None
        else "",
        "dividend_annual": record["dividend_rate"]
        if record["dividend_rate"] is not None
        else "",
        "dividend_yield_pct": record["dividend_yield"]
        if record["dividend_yield"] is not None
        else "",
        "pe_ttm": record["pe_ttm"] if record["pe_ttm"] is not None else "",
        "market_cap": record["market_cap"] if record["market_cap"] is not None else "",
        "fair_pe_low": record["fair_pe_low"]
        if record["fair_pe_low"] is not None
        else "",
        "fair_pe_high": record["fair_pe_high"]
        if record["fair_pe_high"] is not None
        else "",
        "fair_div_low": record["fair_div_low"]
        if record["fair_div_low"] is not None
        else "",
        "fair_div_high": record["fair_div_high"]
        if record["fair_div_high"] is not None
        else "",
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
# الفلتر المالي (screener)
# --------------------------------------------------------------------------
DEFAULT_DATA_FILE = "saudi_stocks.csv"
PIN_STORAGE_KEY = "saudi-fundamentals:pins"

SORT_KEYS = {
    "symbol": "الرمز",
    "price": "السعر",
    "change": "التغير %",
    "pe": "P/E",
    "div-yield": "عائد التوزيعات",
    "earnings-yield": "عائد الأرباح",
    "market-cap": "القيمة السوقية",
    "perf-1w": "أداء أسبوع",
    "perf-1m": "أداء شهر",
    "perf-3m": "أداء 3 شهور",
    "perf-1y": "أداء سنة",
}

# نوافذ الأداء التاريخي: اسم الحقل وعدد الأيام
PERF_WINDOWS = (("perf_1w", 7), ("perf_1m", 30), ("perf_3m", 90), ("perf_1y", 365))


def parse_size(value):
    """'5b' أو '5000000000' أو '1.2T' -> رقم. بيرجّع None لو مش رقم."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower().replace(",", "").replace("_", "")
    factor = 1.0
    for suffix, multiplier in (("t", 1e12), ("b", 1e9), ("m", 1e6), ("k", 1e3)):
        if text.endswith(suffix):
            factor = multiplier
            text = text[:-1]
            break
    try:
        return float(text) * factor
    except ValueError:
        return None


def load_symbols(path):
    """يقرا ملف رموز: CSV بعمود symbol (وأي أعمدة تانية زي name_ar)، أو سطر لكل رمز.

    بيرجّع لستة (symbol, name_ar, name_en). الأكواد الرقمية بتتحول لـ .SR أوتوماتيك.
    """
    rows = []
    with open(path, encoding="utf-8-sig") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [part.strip() for part in line.split(",")]
            head = parts[0].lower()
            if head in ("symbol", "رمز", "الرمز"):
                continue
            symbol = parts[0]
            if not symbol:
                continue
            name_ar = parts[1] if len(parts) > 1 else ""
            name_en = parts[2] if len(parts) > 2 else ""
            if symbol.isdigit():
                symbol += ".SR"
            rows.append((symbol.upper(), name_ar, name_en))
    return rows


def default_data_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), DEFAULT_DATA_FILE)


def price_history(symbol, notes=None):
    """إغلاقات سنتين (تاريخ، إغلاق) من endpoint الشارت. لستة فاضية لو فشل.

    سنتين مش سنة، عشان نافذة السنة تكون كاملة حتى مع أيام الإجازات.
    """
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range=2y&interval=1d"
    )
    try:
        payload = get_json(url)
        result = payload["chart"]["result"][0]
        stamps = result.get("timestamp") or []
        closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    except Exception as exc:
        if notes is not None:
            notes.append(f"تاريخ الأسعار فشل ({type(exc).__name__})")
        return []

    rows = []
    for stamp, close in zip(stamps, closes):
        value = num(close)
        if value is None or value <= 0:
            continue
        rows.append((int(stamp), value))
    rows.sort(key=lambda row: row[0])
    return rows


def performance_from_history(rows):
    """نسبة التغير في أسبوع/شهر/3 شهور/سنة من الإغلاقات. الناقص يبقى None."""
    result = {key: None for key, _ in PERF_WINDOWS}
    if len(rows) < 2:
        return result

    last_ts, last_close = rows[-1]
    for key, days in PERF_WINDOWS:
        target = last_ts - days * 86400
        if target < rows[0][0]:
            continue  # مفيش تاريخ كفاية للسهم ده
        base = None
        for stamp, close in rows:
            if stamp <= target:
                base = close
            else:
                break
        if base is None or base <= 0:
            continue
        result[key] = round((last_close - base) / base * 100, 4)
    return result


def perf_text(value, digits=1):
    """+2.3 أو -4.1 أو «غير متاح»."""
    if value is None:
        return NOT_AVAILABLE
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,.{digits}f}"


FINANCIAL_TYPES = (
    "annualNetIncome",
    "annualTotalRevenue",
    "annualDilutedEPS",
    "annualBasicEPS",
    "annualDividendPerShare",
)


def annual_financials(symbol, limit=5, notes=None):
    """آخر ٥ سنوات مالية: صافي الربح، الإيرادات، EPS، التوزيعات.

    بيرجّع لستة من الأحدث للأقدم: [{"year","net_income","revenue","eps","dividend"}].
    """
    url = (
        "https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/"
        f"timeseries/{urllib.parse.quote(symbol)}?symbol={urllib.parse.quote(symbol)}"
        f"&type={','.join(FINANCIAL_TYPES)}&period1=1262304000&period2=2000000000"
    )
    try:
        payload = get_json(url)
        results = (payload.get("timeseries") or {}).get("result") or []
    except Exception as exc:
        if notes is not None:
            notes.append(f"القوائم السنوية فشلت ({type(exc).__name__})")
        return []

    by_year = {}
    for result in results:
        kinds = (result.get("meta") or {}).get("type") or []
        for kind in FINANCIAL_TYPES:
            if kind not in kinds:
                continue
            for row in result.get(kind) or []:
                date = row.get("asOfDate") or ""
                value = num((row.get("reportedValue") or {}).get("raw"))
                if not date or value is None:
                    continue
                by_year.setdefault(date[:4], {})[kind] = value

    rows = []
    for year in sorted(by_year, reverse=True)[:limit]:
        data = by_year[year]
        rows.append(
            {
                "year": year,
                "net_income": data.get("annualNetIncome"),
                "revenue": data.get("annualTotalRevenue"),
                "eps": first_num(
                    data.get("annualDilutedEPS"), data.get("annualBasicEPS")
                ),
                "dividend": data.get("annualDividendPerShare"),
            }
        )
    return rows


def annual_income_history(symbol, notes=None):
    """الإيرادات وEPS لكل سنة من quoteSummary (incomeStatementHistory).

    بيرجّع {year: {"revenue","eps","net_income"}}. فاضي لو مش متاح.
    """
    try:
        opener, crumb = yahoo_session()
        module = quote_summary_module(symbol, opener, crumb, "incomeStatementHistory")
    except Exception as exc:
        if notes is not None:
            notes.append(f"incomeStatementHistory فشل ({type(exc).__name__})")
        return {}

    statements = module.get("incomeStatementHistory") or []
    out = {}
    for statement in statements:
        end_date = (statement.get("endDate") or {}).get("fmt") or ""
        if not end_date:
            continue
        year = end_date[:4]
        out[year] = {
            "revenue": num((statement.get("totalRevenue") or {}).get("raw")),
            "eps": first_num(
                (statement.get("dilutedEPS") or {}).get("raw"),
                (statement.get("basicEPS") or {}).get("raw"),
            ),
            "net_income": num((statement.get("netIncome") or {}).get("raw")),
        }
    return out


def annual_dividends(symbol, years=6, notes=None):
    """التوزيعات للسهم مجمّعة بالسنة من أحداث التوزيع في endpoint الشارت."""
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range={years}y&interval=1mo&events=div"
    )
    try:
        payload = get_json(url)
        events = (
            (payload["chart"]["result"][0].get("events") or {}).get("dividends") or {}
        )
    except Exception as exc:
        if notes is not None:
            notes.append(f"أحداث التوزيع فشلت ({type(exc).__name__})")
        return {}

    totals = {}
    for event in events.values():
        amount = num(event.get("amount"))
        stamp = event.get("date")
        if amount is None or not stamp:
            continue
        year = datetime.datetime.utcfromtimestamp(int(stamp)).strftime("%Y")
        totals[year] = round(totals.get(year, 0.0) + amount, 6)
    return totals


def check_filters(record, filters):
    """أسباب الرفض المختصرة. لستة فاضية معناها السهم جاهز للتحليل الفني."""
    reasons = []
    price = record["price"]

    def need(label, value):
        if value is None:
            reasons.append(f"{label} غير متاح")
            return False
        return True

    if filters.get("max_pe") is not None and need("مكرر", record["pe_ttm"]):
        if record["pe_ttm"] > filters["max_pe"]:
            reasons.append(f"مكرر {record['pe_ttm']:.2f} أكبر من {filters['max_pe']:g}")

    if filters.get("min_pe") is not None and need("مكرر", record["pe_ttm"]):
        if record["pe_ttm"] < filters["min_pe"]:
            reasons.append(f"مكرر {record['pe_ttm']:.2f} أقل من {filters['min_pe']:g}")

    if filters.get("min_div_yield") is not None and need(
        "عائد توزيعات", record["dividend_yield"]
    ):
        if record["dividend_yield"] < filters["min_div_yield"]:
            reasons.append(
                f"عائد توزيعات {record['dividend_yield']:.2f}%"
                f" أقل من {filters['min_div_yield']:g}%"
            )

    if filters.get("max_div_yield") is not None and need(
        "عائد توزيعات", record["dividend_yield"]
    ):
        if record["dividend_yield"] > filters["max_div_yield"]:
            reasons.append(
                f"عائد توزيعات {record['dividend_yield']:.2f}%"
                f" أكبر من {filters['max_div_yield']:g}%"
            )

    if filters.get("min_earnings_yield") is not None and need(
        "عائد أرباح", record["earnings_yield"]
    ):
        if record["earnings_yield"] < filters["min_earnings_yield"]:
            reasons.append(
                f"عائد أرباح {record['earnings_yield']:.2f}%"
                f" أقل من {filters['min_earnings_yield']:g}%"
            )

    if filters.get("min_market_cap") is not None and need(
        "قيمة سوقية", record["market_cap"]
    ):
        if record["market_cap"] < filters["min_market_cap"]:
            reasons.append(
                f"قيمة سوقية {human(record['market_cap'])}"
                f" أقل من {human(filters['min_market_cap'])}"
            )

    if filters.get("min_price") is not None and need("سعر", price):
        if price < filters["min_price"]:
            reasons.append(f"سعر {price:.2f} أقل من {filters['min_price']:g}")

    if filters.get("max_price") is not None and need("سعر", price):
        if price > filters["max_price"]:
            reasons.append(f"سعر {price:.2f} أكبر من {filters['max_price']:g}")

    return reasons


def sort_value(record, key):
    return {
        "symbol": record["symbol"],
        "price": record["price"],
        "change": record["change_pct"],
        "pe": record["pe_ttm"],
        "div-yield": record["dividend_yield"],
        "earnings-yield": record["earnings_yield"],
        "market-cap": record["market_cap"],
        "perf-1w": record.get("perf_1w"),
        "perf-1m": record.get("perf_1m"),
        "perf-3m": record.get("perf_3m"),
        "perf-1y": record.get("perf_1y"),
    }.get(key)


def sort_records(records, key):
    """يرتّب: القيم الناقصة آخر الحاجة دايمًا."""
    if key == "symbol":
        return sorted(records, key=lambda r: r["symbol"])
    with_value = [r for r in records if sort_value(r, key) is not None]
    without_value = [r for r in records if sort_value(r, key) is None]
    with_value.sort(key=lambda r: sort_value(r, key), reverse=True)
    return with_value + without_value


def sort_ready_first(records):
    """الجاهزين للتحليل الفني الأول، وبعدهم الباقي بنفس ترتيب --sort."""
    ready = [r for r in records if not r["reasons"]]
    not_ready = [r for r in records if r["reasons"]]
    return ready + not_ready


def short_name(record, limit=30):
    name = record.get("name_en") or record.get("name") or record.get("name_ar") or ""
    if len(name) > limit:
        name = name[: limit - 1] + "…"
    return name


def print_screener(records, sort_key, skipped):
    passed = [r for r in records if not r["reasons"]]
    failed = [r for r in records if r["reasons"]]

    headers = (
        "SYMBOL",
        "COMPANY",
        "PRICE",
        "CHG%",
        "1W%",
        "1M%",
        "3M%",
        "1Y%",
        "P/E",
        "DIV%",
        "EARN%",
        "MKT CAP",
        "READY",
    )
    rows = []
    for record in records:
        change = record["change_pct"]
        rows.append(
            (
                record["symbol"],
                short_name(record),
                fmt(record["price"], 2),
                signed(change, 2) if change is not None else NOT_AVAILABLE,
                perf_text(record.get("perf_1w")),
                perf_text(record.get("perf_1m")),
                perf_text(record.get("perf_3m")),
                perf_text(record.get("perf_1y")),
                fmt(record["pe_ttm"], 2),
                fmt(record["dividend_yield"], 2),
                fmt(record["earnings_yield"], 2),
                human(record["market_cap"]),
                "✅" if not record["reasons"] else "❌",
            )
        )

    widths = []
    for index, header in enumerate(headers):
        longest = max([len(header)] + [len(row[index]) for row in rows]) if rows else len(header)
        widths.append(longest)

    def line(values):
        return "  ".join(
            value.ljust(widths[index]) for index, value in enumerate(values)
        ).rstrip()

    separator = "=" * len(line(headers))
    print()
    print(separator)
    print(line(headers))
    print(separator)
    for row in rows:
        print(line(row))
    print(separator)
    print(f"  جاهز للفني: {len(passed)} من {len(records)}")
    if passed:
        print("  " + " · ".join(r["symbol"] for r in passed))
        print()
        print("  آخر ٥ سنوات مالية (صافي الربح):")
        for record in passed:
            years = record.get("financials") or []
            if not years:
                print(f"    {record['symbol']:<10} غير متاح")
                continue
            parts = []
            for item in years:
                value = (
                    human(item["net_income"])
                    if item["net_income"] is not None
                    else NOT_AVAILABLE
                )
                parts.append(f"{item['year']}: {value}")
            print(f"    {record['symbol']:<10} " + " · ".join(parts))
    if failed:
        print()
        print("  اللي ما عدّاش:")
        for record in failed:
            print(f"    {record['symbol']:<10} ❌ {'، '.join(record['reasons'])}")
    if skipped:
        print()
        print("  رموز اتخطّت (مفيش بيانات):")
        for symbol, why in skipped:
            print(f"    {symbol:<10} {why}")
    print()
    print(
        f"  الترتيب: الجاهزين للفني الأول، وبعدهم "
        f"{SORT_KEYS.get(sort_key, sort_key)} (الأعلى الأول)"
    )
    print("  المصدر: Yahoo Finance — الأرقام ممكن تكون متأخرة أو مش محدّثة.")
    print()


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>فلتر السوق السعودي</title>
<style>
:root{--bg:#131722;--panel:#1e222d;--line:#2a2e39;--text:#d1d4dc;--muted:#787b86;--green:#26a69a;--red:#ef5350}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:"Segoe UI",Tahoma,Arial,sans-serif;font-size:13px}
header{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;padding:10px 14px;border-bottom:1px solid var(--line)}
h1{font-size:15px;margin:0;font-weight:600;color:#fff}
.meta{color:var(--muted);font-size:11px}
.controls{display:flex;gap:10px;flex-wrap:wrap;padding:8px 14px;background:var(--panel);border-bottom:1px solid var(--line)}
label{display:flex;flex-direction:column;gap:2px;font-size:11px;color:var(--muted)}
input{background:#131722;border:1px solid var(--line);color:var(--text);border-radius:4px;padding:3px 6px;font-size:12px;width:88px;font-family:inherit}
input.search{width:210px}
input:focus{outline:1px solid #2962ff;border-color:#2962ff}
.passing{padding:8px 14px;border-bottom:1px solid var(--line);background:#161b26;font-size:12px}
.passing b{color:#fff}
.wrap{overflow:auto;max-height:calc(100vh - 190px)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:3px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{position:sticky;top:0;background:#1e222d;cursor:pointer;font-weight:600;font-size:11px;color:var(--muted);user-select:none;z-index:1}
th:hover{color:var(--text)}
th.sorted{color:#2962ff}
tbody tr{height:26px}
tbody tr:hover{background:#1e222d}
tr.pinned{background:#1a1f2e}
tr.pinned td:first-child{box-shadow:inset 2px 0 0 #f0b90b}
.pin{cursor:pointer;user-select:none;text-align:center;width:28px;font-size:13px;opacity:.45}
.pin:hover{opacity:1}
.pin.on{opacity:1}
.sym{font-weight:600;color:#fff}
.name{color:var(--text)}
.num{text-align:left}
.pos{color:var(--green)}.neg{color:var(--red)}
.toggle{background:#131722;border:1px solid var(--line);color:var(--text);border-radius:4px;padding:5px 12px;font-size:12px;font-family:inherit;cursor:pointer;margin-top:11px;display:inline-flex;align-items:center;gap:6px}
.toggle:hover{border-color:#2962ff;color:#fff}
.toggle.on{background:rgba(38,166,154,.15);border-color:var(--green);color:var(--green);font-weight:600}
td.tech{white-space:normal;min-width:200px;font-size:11px;vertical-align:middle}
td.tech-ready{text-align:center}
.badge{display:inline-flex;align-items:center;justify-content:center;width:17px;height:17px;border-radius:50%;color:#fff;font-size:11px;font-weight:700;line-height:1;vertical-align:middle;flex:0 0 auto}
.badge-ok{background:var(--green)}
.badge-no{background:var(--red)}
.tech-reason{color:#f28b82}
footer{padding:8px 14px;color:var(--muted);font-size:11px;border-top:1px solid var(--line)}
</style>
</head>
<body>
<header>
  <h1>فلتر السوق السعودي</h1>
  <span class="meta" id="meta"></span>
</header>
<div class="controls">
  <label>بحث (رمز أو اسم)<input class="search" id="q" placeholder="2222 أو أرامكو أو Aramco"></label>
  <label>أقصى P/E<input id="maxPe" type="number" step="0.1"></label>
  <label>أقل عائد توزيعات %<input id="minDiv" type="number" step="0.1"></label>
  <label>أقل عائد أرباح %<input id="minEarn" type="number" step="0.1"></label>
  <label>أقل قيمة سوقية (مليار)<input id="minCap" type="number" step="1"></label>
  <label>أقل سعر<input id="minPrice" type="number" step="0.01"></label>
  <label>أعلى سعر<input id="maxPrice" type="number" step="0.01"></label>
  <button type="button" class="toggle" id="onlyReady" aria-pressed="false">اعرض الجاهزين للفني بس</button>
</div>
<div class="passing" id="passing"></div>
<div class="wrap">
<table>
<thead><tr>
  <th data-key="pin" title="تثبيت">📌</th>
  <th data-key="symbol">الرمز</th>
  <th data-key="name">الشركة</th>
  <th data-key="tech">جاهز للفني</th>
  <th data-key="price">السعر</th>
  <th data-key="change_pct">التغير %</th>
  <th data-key="perf_1w">أسبوع %</th>
  <th data-key="perf_1m">شهر %</th>
  <th data-key="perf_3m">3 شهور %</th>
  <th data-key="perf_1y">سنة %</th>
__YEAR_HEADERS__
  <th data-key="pe">P/E</th>
  <th data-key="div_yield">عائد التوزيعات %</th>
  <th data-key="earn_yield">عائد الأرباح %</th>
  <th data-key="mkt_cap">القيمة السوقية</th>
  <th data-key="fair_pe">نطاق المكرر</th>
  <th data-key="fair_div">نطاق التوزيعات</th>
</tr></thead>
<tbody id="rows"></tbody>
</table>
</div>
<footer id="foot"></footer>
<script>
const DATA = __DATA__;
const DEFAULTS = __DEFAULTS__;
const META = __META__;
const PIN_KEY = "__PIN_KEY__";
const YEARS = __YEARS__;

let pins = new Set();
try { pins = new Set(JSON.parse(localStorage.getItem(PIN_KEY) || "[]")); } catch (e) { pins = new Set(); }
let sortKey = "tech";
let sortDir = 1;

const nf = (v, d) => (v === null || v === undefined || isNaN(v)) ? "—"
  : Number(v).toLocaleString("en-US", {minimumFractionDigits: d, maximumFractionDigits: d});
const capText = v => (v === null || v === undefined) ? "—"
  : (v >= 1e12 ? (v / 1e12).toFixed(2) + "T" : v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : (v / 1e6).toFixed(0) + "M");
const rangeText = (lo, hi) => (lo === null || hi === null) ? "—" : nf(lo, 2) + " - " + nf(hi, 2);

function val(id) {
  const el = document.getElementById(id);
  const v = parseFloat(el.value);
  return isNaN(v) ? null : v;
}

function currentFilters() {
  return {
    q: document.getElementById("q").value.trim().toLowerCase(),
    maxPe: val("maxPe"),
    minDiv: val("minDiv"),
    minEarn: val("minEarn"),
    minCap: val("minCap"),
    minPrice: val("minPrice"),
    maxPrice: val("maxPrice"),
    onlyReady: document.getElementById("onlyReady").classList.contains("on")
  };
}

function evaluate(r, f) {
  const why = [];
  if (f.maxPe !== null) {
    if (r.pe === null) why.push("مكرر غير متاح");
    else if (r.pe > f.maxPe) why.push("مكرر " + nf(r.pe, 2) + " أكبر من " + f.maxPe);
  }
  if (f.minDiv !== null) {
    if (r.div_yield === null) why.push("عائد توزيعات غير متاح");
    else if (r.div_yield < f.minDiv) why.push("عائد توزيعات " + nf(r.div_yield, 2) + "% أقل من " + f.minDiv + "%");
  }
  if (f.minEarn !== null) {
    if (r.earn_yield === null) why.push("عائد أرباح غير متاح");
    else if (r.earn_yield < f.minEarn) why.push("عائد أرباح " + nf(r.earn_yield, 2) + "% أقل من " + f.minEarn + "%");
  }
  if (f.minCap !== null) {
    if (r.mkt_cap === null) why.push("قيمة سوقية غير متاحة");
    else if (r.mkt_cap < f.minCap * 1e9) why.push("قيمة سوقية " + capText(r.mkt_cap) + " أقل من " + f.minCap + "B");
  }
  if (f.minPrice !== null) {
    if (r.price === null) why.push("سعر غير متاح");
    else if (r.price < f.minPrice) why.push("سعر " + nf(r.price, 2) + " أقل من " + f.minPrice);
  }
  if (f.maxPrice !== null) {
    if (r.price === null) why.push("سعر غير متاح");
    else if (r.price > f.maxPrice) why.push("سعر " + nf(r.price, 2) + " أكبر من " + f.maxPrice);
  }
  return why;
}

function matches(r, q) {
  if (!q) return true;
  return (r.symbol + " " + (r.name_ar || "") + " " + (r.name_en || "")).toLowerCase().indexOf(q) !== -1;
}

function field(r, key) {
  switch (key) {
    case "symbol": return r.symbol;
    case "name": return r.name_ar || r.name_en || "";
    case "price": return r.price;
    case "change_pct": return r.change_pct;
    case "perf_1w": return r.perf_1w;
    case "perf_1m": return r.perf_1m;
    case "perf_3m": return r.perf_3m;
    case "perf_1y": return r.perf_1y;
    case "year-head": return null;
    case "pe": return r.pe;
    case "div_yield": return r.div_yield;
    case "earn_yield": return r.earn_yield;
    case "mkt_cap": return r.mkt_cap;
    case "fair_pe": return r.fair_pe_low;
    case "fair_div": return r.fair_div_low;
    case "tech": return null;
    default:
      if (key.charAt(0) === "y" && key.length === 5) {
        const f = r.fin && r.fin[key.slice(1)];
        return f ? f.ni : null;
      }
      return null;
  }
}

function compare(a, b) {
  // المثبت الأول، وبعده الجاهزين للفني
  const pa = pins.has(a.r.symbol) ? 1 : 0;
  const pb = pins.has(b.r.symbol) ? 1 : 0;
  if (pa !== pb) return pb - pa;
  const ra = a.why.length === 0 ? 0 : 1;
  const rb = b.why.length === 0 ? 0 : 1;
  if (sortKey === "tech") {
    if (ra !== rb) return (ra - rb) * sortDir;
    return 0;
  }
  if (ra !== rb) return ra - rb;
  const av = field(a.r, sortKey);
  const bv = field(b.r, sortKey);
  if (av === null && bv === null) return 0;
  if (av === null) return 1;
  if (bv === null) return -1;
  if (typeof av === "string") return av.localeCompare(bv, "ar") * sortDir;
  return (av - bv) * sortDir;
}

function compact(v) {
  if (v === null || v === undefined) return "—";
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(1) + "B";
  if (a >= 1e6) return (v / 1e6).toFixed(0) + "M";
  return nf(v, 0);
}

function yearCell(r, year) {
  const f = r.fin && r.fin[year];
  if (!f || f.ni === null || f.ni === undefined) return '<td class="num">—</td>';
  const cls = f.ni >= 0 ? "pos" : "neg";
  const tip = "إيرادات: " + compact(f.rev) + " | EPS: " + (f.eps === null ? "غير متاح" : nf(f.eps, 2)) +
              " | توزيعات/سهم: " + (f.div === null ? "غير متاح" : nf(f.div, 2));
  return '<td class="num ' + cls + '" title="' + tip + '">' + compact(f.ni) + "</td>";
}

function perfCell(v) {
  if (v === null || v === undefined) return '<td class="num">—</td>';
  const cls = v >= 0 ? "pos" : "neg";
  return '<td class="num ' + cls + '">' + (v > 0 ? "+" : "") + nf(v, 1) + "</td>";
}

function rowHtml(r, why) {
  const pinned = pins.has(r.symbol);
  const changeClass = r.change_pct === null ? "" : (r.change_pct >= 0 ? "pos" : "neg");
  const cells = [
    '<td class="pin' + (pinned ? " on" : "") + '" data-pin="' + r.symbol + '">' + (pinned ? "📌" : "☆") + "</td>",
    '<td class="sym">' + r.symbol.replace(".SR", "") + "</td>",
    '<td class="name">' + (r.name_ar || r.name_en || "") + "</td>",
    '<td class="tech ' + (why.length ? "tech-bad" : "tech-ready") + '" title="جاهز للتحليل الفني">' +
      (why.length
        ? '<span class="badge badge-no">✕</span> <span class="tech-reason">' + why.join("، ") + "</span>"
        : '<span class="badge badge-ok">✓</span>') + "</td>",
    '<td class="num">' + nf(r.price, 2) + "</td>",
    '<td class="num ' + changeClass + '">' + (r.change_pct === null ? "—" : (r.change_pct > 0 ? "+" : "") + nf(r.change_pct, 2)) + "</td>",
    perfCell(r.perf_1w),
    perfCell(r.perf_1m),
    perfCell(r.perf_3m),
    perfCell(r.perf_1y),
    ...YEARS.map(y => yearCell(r, y)),
    '<td class="num">' + nf(r.pe, 2) + "</td>",
    '<td class="num">' + nf(r.div_yield, 2) + "</td>",
    '<td class="num">' + nf(r.earn_yield, 2) + "</td>",
    '<td class="num">' + capText(r.mkt_cap) + "</td>",
    '<td class="num">' + rangeText(r.fair_pe_low, r.fair_pe_high) + "</td>",
    '<td class="num">' + rangeText(r.fair_div_low, r.fair_div_high) + "</td>"
  ];
  return '<tr class="' + (pinned ? "pinned" : "") + '">' + cells.join("") + "</tr>";
}

function render() {
  const f = currentFilters();
  const all = DATA.filter(r => matches(r, f.q)).map(r => ({r: r, why: evaluate(r, f)}));
  const rows = f.onlyReady ? all.filter(x => x.why.length === 0) : all;
  rows.sort(compare);
  document.getElementById("rows").innerHTML = rows.map(x => rowHtml(x.r, x.why)).join("");
  const passed = rows.filter(x => x.why.length === 0);
  document.getElementById("passing").innerHTML = all.length
    ? "جاهز للفني: <b>" + passed.length + "</b> من " + all.length +
      (passed.length ? " — " + passed.map(x => x.r.symbol.replace(".SR", "")).join(" · ") : "")
    : "مفيش صفوف مطابقة للبحث";
  const sortedTh = document.querySelector('th[data-key="' + sortKey + '"]');
  const sortName = sortedTh ? sortedTh.textContent.trim() : sortKey;
  const sortDirText = sortKey === "tech"
    ? (sortDir > 0 ? " (الجاهزين الأول)" : " (المرفوضين الأول)")
    : (sortDir < 0 ? " (الأعلى)" : " (الأقل)");
  document.getElementById("foot").textContent =
    META + " · المثبت " + pins.size + " · الترتيب: " + sortName + sortDirText +
    " · ده تقدير وتجميع بيانات، مش نصيحة استثمارية.";
  document.querySelectorAll("th[data-key]").forEach(th => {
    th.classList.toggle("sorted", th.dataset.key === sortKey);
  });
}

document.getElementById("rows").addEventListener("click", event => {
  const cell = event.target.closest("[data-pin]");
  if (!cell) return;
  const symbol = cell.getAttribute("data-pin");
  if (pins.has(symbol)) pins.delete(symbol); else pins.add(symbol);
  try { localStorage.setItem(PIN_KEY, JSON.stringify(Array.from(pins))); } catch (e) {}
  render();
});

document.querySelectorAll("th[data-key]").forEach(th => {
  th.addEventListener("click", () => {
    const key = th.dataset.key;
    if (key === "pin") return;
    if (sortKey === key) sortDir = -sortDir;
    else { sortKey = key; sortDir = (key === "symbol" || key === "name" || key === "tech") ? 1 : -1; }
    render();
  });
});

["q", "maxPe", "minDiv", "minEarn", "minCap", "minPrice", "maxPrice"].forEach(id => {
  document.getElementById(id).addEventListener("input", render);
});
document.getElementById("onlyReady").addEventListener("click", () => {
  const btn = document.getElementById("onlyReady");
  const on = !btn.classList.contains("on");
  btn.classList.toggle("on", on);
  btn.setAttribute("aria-pressed", on ? "true" : "false");
  render();
});

function setDefault(id, value) {
  if (value !== null && value !== undefined) document.getElementById(id).value = value;
}
setDefault("maxPe", DEFAULTS.max_pe);
setDefault("minDiv", DEFAULTS.min_div);
setDefault("minEarn", DEFAULTS.min_earn);
setDefault("minCap", DEFAULTS.min_cap);
setDefault("minPrice", DEFAULTS.min_price);
setDefault("maxPrice", DEFAULTS.max_price);

document.getElementById("meta").textContent = META;
render();
</script>
</body>
</html>
"""


def build_html(records, filters, sort_key, generated_at):
    """صفحة HTML واحدة (RTL، ملف واحد، من غير سيرفر ولا مكتبات خارجية)."""
    payload = []
    for record in records:
        payload.append(
            {
                "symbol": record["symbol"],
                "name_ar": record.get("name_ar") or "",
                "name_en": record.get("name_en") or record.get("name") or "",
                "price": record["price"],
                "change": record["change"],
                "change_pct": record["change_pct"],
                "pe": record["pe_ttm"],
                "div_yield": record["dividend_yield"],
                "earn_yield": record["earnings_yield"],
                "mkt_cap": record["market_cap"],
                "perf_1w": record.get("perf_1w"),
                "perf_1m": record.get("perf_1m"),
                "perf_3m": record.get("perf_3m"),
                "perf_1y": record.get("perf_1y"),
                "fin": {
                    item["year"]: {
                        "ni": item["net_income"],
                        "rev": item["revenue"],
                        "eps": item["eps"],
                        "div": item["dividend"],
                    }
                    for item in (record.get("financials") or [])
                },
                "fair_pe_low": record["fair_pe_low"],
                "fair_pe_high": record["fair_pe_high"],
                "fair_div_low": record["fair_div_low"],
                "fair_div_high": record["fair_div_high"],
                "passed": not record["reasons"],
            }
        )

    defaults = {
        "max_pe": filters.get("max_pe"),
        "min_div": filters.get("min_div_yield"),
        "min_earn": filters.get("min_earnings_yield"),
        "min_cap": None
        if filters.get("min_market_cap") is None
        else round(filters["min_market_cap"] / 1e9, 4),
        "min_price": filters.get("min_price"),
        "max_price": filters.get("max_price"),
    }
    years = sorted(
        {item["year"] for record in records for item in (record.get("financials") or [])},
        reverse=True,
    )[:5]

    meta = (
        f"بيانات Yahoo Finance — {generated_at} — {len(records)} سهم — "
        f"السعر العادل تقدير من افتراضاتك"
    )

    return (
        HTML_TEMPLATE.replace("__DATA__", json.dumps(payload, ensure_ascii=False))
        .replace("__DEFAULTS__", json.dumps(defaults, ensure_ascii=False))
        .replace("__META__", json.dumps(meta, ensure_ascii=False))
        .replace("__PIN_KEY__", PIN_STORAGE_KEY)
        .replace("__YEAR_HEADERS__", "".join(
            f'\n  <th data-key="y{year}">{year}</th>' for year in years
        ))
        .replace("__YEARS__", json.dumps(years))
    )


def write_html(records, filters, sort_key, path):
    generated_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    html = build_html(records, filters, sort_key, generated_at)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
    print(f"الصفحة اتحفظت في: {path}")


def to_screener_csv_row(record):
    return {
        "symbol": record["symbol"],
        "name_ar": record.get("name_ar") or "",
        "name_en": record.get("name_en") or record.get("name") or "",
        "price": record["price"] if record["price"] is not None else "",
        "change": record["change"] if record["change"] is not None else "",
        "change_pct": record["change_pct"] if record["change_pct"] is not None else "",
        "eps_ttm": record["eps_ttm"] if record["eps_ttm"] is not None else "",
        "earnings_yield_pct": record["earnings_yield"]
        if record["earnings_yield"] is not None
        else "",
        "dividend_annual": record["dividend_rate"]
        if record["dividend_rate"] is not None
        else "",
        "dividend_yield_pct": record["dividend_yield"]
        if record["dividend_yield"] is not None
        else "",
        "pe_ttm": record["pe_ttm"] if record["pe_ttm"] is not None else "",
        "market_cap": record["market_cap"] if record["market_cap"] is not None else "",
        "fair_pe_low": record["fair_pe_low"] if record["fair_pe_low"] is not None else "",
        "fair_pe_high": record["fair_pe_high"]
        if record["fair_pe_high"] is not None
        else "",
        "fair_div_low": record["fair_div_low"]
        if record["fair_div_low"] is not None
        else "",
        "fair_div_high": record["fair_div_high"]
        if record["fair_div_high"] is not None
        else "",
        "net_income": record["net_income"] if record["net_income"] is not None else "",
        "net_income_period": record["net_income_period"] or "",
        "perf_1w_pct": record.get("perf_1w") if record.get("perf_1w") is not None else "",
        "perf_1m_pct": record.get("perf_1m") if record.get("perf_1m") is not None else "",
        "perf_3m_pct": record.get("perf_3m") if record.get("perf_3m") is not None else "",
        "perf_1y_pct": record.get("perf_1y") if record.get("perf_1y") is not None else "",
        "tech_ready": "نعم" if not record["reasons"] else "لا",
        "tech_reason": "، ".join(record["reasons"]),
    }


def write_financials_csv(records, path):
    """صف لكل سنة: الرمز، السنة، صافي الربح، الإيرادات، EPS، التوزيعات."""
    rows = []
    for record in records:
        for item in record.get("financials") or []:
            rows.append(
                {
                    "symbol": record["symbol"],
                    "name_ar": record.get("name_ar") or "",
                    "name_en": record.get("name_en") or "",
                    "year": item["year"],
                    "net_income": ""
                    if item["net_income"] is None
                    else item["net_income"],
                    "revenue": "" if item["revenue"] is None else item["revenue"],
                    "eps": "" if item["eps"] is None else item["eps"],
                    "dividend_per_share": ""
                    if item["dividend"] is None
                    else item["dividend"],
                }
            )
    if not rows:
        return None
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"ملف القوائم السنوية اتحفظ في: {path}")
    return path


def write_screener_csv(records, path):
    rows = [to_screener_csv_row(r) for r in records]
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"الـCSV اتحفظ في: {path}")


def run_screener(args, parser):
    filters = {
        "max_pe": args.max_pe,
        "min_pe": args.min_pe,
        "min_div_yield": args.min_div_yield,
        "max_div_yield": args.max_div_yield,
        "min_earnings_yield": args.min_earnings_yield,
        "min_market_cap": parse_size(args.min_market_cap),
        "min_price": args.min_price,
        "max_price": args.max_price,
    }
    if args.min_market_cap is not None and filters["min_market_cap"] is None:
        parser.error(f"--min-market-cap مش رقم مفهوم: {args.min_market_cap}")

    if args.symbols_file:
        source = args.symbols_file
    else:
        source = args.data_file or default_data_path()
    if not os.path.exists(source):
        parser.error(f"ملف الرموز مش موجود: {source}")

    pairs = load_symbols(source)
    if not pairs:
        parser.error(f"ملف الرموز فاضي: {source}")

    pe_range = (args.pe_min, args.pe_max)
    yield_range = (args.yield_min, args.yield_max)

    print(f"  بجيب بيانات {len(pairs)} سهم من {source} ...")
    records, skipped = [], []
    for symbol, name_ar, name_en in pairs:
        try:
            record = build_record(
                symbol, verbose=args.verbose, pe_range=pe_range, yield_range=yield_range
            )
        except Exception as exc:  # سهم واحد ما يكسرش التشغيل كله
            skipped.append((symbol, f"فشل ({type(exc).__name__})"))
            continue
        if record["price"] is None and record["eps_ttm"] is None:
            skipped.append((symbol, "مفيش بيانات من Yahoo"))
            continue
        record["name_ar"] = name_ar
        record["name_en"] = name_en or record.get("name") or ""
        try:
            record.update(performance_from_history(price_history(symbol)))
        except Exception:  # التاريخ ما يكسرش التشغيل
            record.update({key: None for key, _ in PERF_WINDOWS})
        try:
            record["financials"] = annual_financials(symbol)
        except Exception:
            record["financials"] = []
        if record["financials"]:
            try:
                income = annual_income_history(symbol)
            except Exception:
                income = {}
            try:
                dividends = annual_dividends(symbol)
            except Exception:
                dividends = {}
            for item in record["financials"]:
                year = item["year"]
                extra = income.get(year) or {}
                if item["revenue"] is None:
                    item["revenue"] = extra.get("revenue")
                if item["eps"] is None:
                    item["eps"] = extra.get("eps")
                if item["dividend"] is None:
                    item["dividend"] = dividends.get(year)
        record["reasons"] = check_filters(record, filters)
        records.append(record)

    if not records:
        print("مفيش ولا سهم رجع بيانات. يمكن الرموز غلط أو الاتصال بالانترنت واقف.")
        return 1

    records = sort_ready_first(sort_records(records, args.sort))
    print_screener(records, args.sort, skipped)

    if args.csv:
        write_screener_csv(records, args.csv)
        base = args.csv
        for suffix in (".csv", ".CSV"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        write_financials_csv(records, args.financials_csv or base + "_financials.csv")
    elif args.financials_csv:
        write_financials_csv(records, args.financials_csv)
    if args.html:
        write_html(records, filters, args.sort, args.html)
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2, default=str))

    passed = [r for r in records if not r["reasons"]]
    return 0 if passed else 2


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
    parser.add_argument(
        "--pe-min",
        type=float,
        default=DEFAULT_PE_RANGE[0],
        help=f"أقل مكرر ربحية في التقييم (الافتراضي {DEFAULT_PE_RANGE[0]:g})",
    )
    parser.add_argument(
        "--pe-max",
        type=float,
        default=DEFAULT_PE_RANGE[1],
        help=f"أعلى مكرر ربحية في التقييم (الافتراضي {DEFAULT_PE_RANGE[1]:g})",
    )
    parser.add_argument(
        "--yield-min",
        type=float,
        default=DEFAULT_YIELD_RANGE[0],
        help=f"أقل عائد توزيعات مطلوب %% (الافتراضي {DEFAULT_YIELD_RANGE[0]:g})",
    )
    parser.add_argument(
        "--yield-max",
        type=float,
        default=DEFAULT_YIELD_RANGE[1],
        help=f"أعلى عائد توزيعات مطلوب %% (الافتراضي {DEFAULT_YIELD_RANGE[1]:g})",
    )
    parser.add_argument(
        "--screen",
        action="store_true",
        help="فلتر مالي: تقييم لستة أسهم بشروط وتعلّم على اللي عدّى",
    )
    parser.add_argument(
        "--symbols-file",
        metavar="PATH",
        help="ملف رموز للفلتر (CSV بعمود symbol أو سطر لكل رمز)",
    )
    parser.add_argument(
        "--data-file",
        metavar="PATH",
        help=f"ملف الرموز الافتراضي (الافتراضي: {DEFAULT_DATA_FILE} جنب السكريبت)",
    )
    parser.add_argument("--html", metavar="PATH", help="حفظ صفحة HTML للفلتر")
    parser.add_argument(
        "--financials-csv",
        metavar="PATH",
        help="ملف القوائم السنوية (صف لكل سنة) — افتراضيًا جنب الـCSV بـ_financials",
    )
    parser.add_argument(
        "--sort",
        choices=sorted(SORT_KEYS),
        default="div-yield",
        help="ترتيب الأسهم اللي عدّت (الافتراضي: عائد التوزيعات)",
    )
    parser.add_argument("--max-pe", type=float, help="أقصى مكرر ربحية")
    parser.add_argument("--min-pe", type=float, help="أقل مكرر ربحية")
    parser.add_argument("--min-div-yield", type=float, help="أقل عائد توزيعات %%")
    parser.add_argument("--max-div-yield", type=float, help="أعلى عائد توزيعات %%")
    parser.add_argument("--min-earnings-yield", type=float, help="أقل عائد أرباح %%")
    parser.add_argument(
        "--min-market-cap",
        help="أقل قيمة سوقية، زي 5000000000 أو 5b أو 1.5t",
    )
    parser.add_argument("--min-price", type=float, help="أقل سعر")
    parser.add_argument("--max-price", type=float, help="أعلى سعر")
    args = parser.parse_args(argv)

    if args.pe_min <= 0 or args.pe_max <= 0 or args.pe_min > args.pe_max:
        parser.error("--pe-min لازم يكون أكبر من صفر وأصغر من --pe-max")
    if args.yield_min <= 0 or args.yield_max <= 0 or args.yield_min >= args.yield_max:
        parser.error("--yield-min لازم يكون أكبر من صفر وأصغر من --yield-max")

    pe_range = (args.pe_min, args.pe_max)
    yield_range = (args.yield_min, args.yield_max)

    screener_mode = bool(
        args.screen
        or args.html
        or args.symbols_file
        or any(
            value is not None
            for value in (
                args.max_pe,
                args.min_pe,
                args.min_div_yield,
                args.max_div_yield,
                args.min_earnings_yield,
                args.min_market_cap,
                args.min_price,
                args.max_price,
            )
        )
    )
    if screener_mode:
        return run_screener(args, parser)

    symbols = args.symbols or [DEFAULT_SYMBOL]
    records = [
        build_record(
            symbol,
            verbose=args.verbose,
            pe_range=pe_range,
            yield_range=yield_range,
        )
        for symbol in symbols
    ]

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
