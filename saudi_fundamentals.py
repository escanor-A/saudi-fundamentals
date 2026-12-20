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
    args = parser.parse_args(argv)

    if args.pe_min <= 0 or args.pe_max <= 0 or args.pe_min > args.pe_max:
        parser.error("--pe-min لازم يكون أكبر من صفر وأصغر من --pe-max")
    if args.yield_min <= 0 or args.yield_max <= 0 or args.yield_min >= args.yield_max:
        parser.error("--yield-min لازم يكون أكبر من صفر وأصغر من --yield-max")

    pe_range = (args.pe_min, args.pe_max)
    yield_range = (args.yield_min, args.yield_max)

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
