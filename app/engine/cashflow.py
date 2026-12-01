"""Reads a bank or accounting CSV export and gives general cash-flow observations. Pure functions.

Data minimization: only a small summary (monthly totals and a few ratios) is ever kept. Individual
transactions, descriptions and the file itself are discarded by the caller. Observations are general
and educational. They are not a credit decision, an offer, or financial advice.
"""
import csv
import io
import re
import statistics
from datetime import datetime

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 20000
MIN_TRANSACTIONS = 10
MIN_MONTHS = 2

DISCLAIMER = ("These are general observations from the numbers you uploaded. They are not a loan offer, "
              "an approval, or financial advice.")

_DATE_NAMES = {"date", "posted date", "posting date", "transaction date", "trans date", "post date"}
_AMOUNT_NAMES = {"amount", "transaction amount"}
_DEBIT_NAMES = {"debit", "debits", "withdrawal", "withdrawals", "money out", "payments", "paid out"}
_CREDIT_NAMES = {"credit", "credits", "deposit", "deposits", "money in", "paid in"}
_DESC_NAMES = {"description", "memo", "details", "payee", "name", "transaction description"}
_DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%d-%b-%Y", "%b %d, %Y", "%m-%d-%Y", "%Y/%m/%d")
_TRANSFER = re.compile(r"\b(transfer|xfer|trnsfr)\b", re.I)


class StatementError(ValueError):
    """The file could not be read. The message is safe to show the applicant."""


def _norm(cell):
    return re.sub(r"\s+", " ", (cell or "").strip().lower())


def _parse_date(text):
    text = (text or "").strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _parse_amount(text):
    """'$1,234.50' -> 1234.5, '(200.00)' or '-200' -> -200.0. None if blank or not a number."""
    t = (text or "").strip().replace("$", "").replace(",", "").replace(" ", "")
    if not t:
        return None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    if t.endswith("-"):
        neg, t = True, t[:-1]
    try:
        value = float(t)
    except ValueError:
        return None
    return -abs(value) if neg else value


def decode_statement(data):
    if len(data) > MAX_BYTES:
        raise StatementError("That file is larger than 2 MB. Please export a shorter date range.")
    if b"\x00" in data[:2048]:
        raise StatementError("Please upload a CSV export (not a PDF or image). Most banks and QuickBooks offer one.")
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise StatementError("We couldn't read that file. Please upload a CSV export.")


def parse_statement_csv(text):
    """Returns [(datetime, amount)] with money in positive and money out negative.
    Transfers between the owner's own accounts are left out so they don't inflate deposits."""
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if len(rows) > MAX_ROWS:
        raise StatementError("That file has too many rows. Please export a shorter date range.")

    header_idx, cols = None, {}
    for i, row in enumerate(rows[:15]):
        names = [_norm(c) for c in row]
        date_i = next((j for j, n in enumerate(names) if n in _DATE_NAMES), None)
        if date_i is None:
            continue
        amt_i = next((j for j, n in enumerate(names) if n in _AMOUNT_NAMES), None)
        deb_i = next((j for j, n in enumerate(names) if n in _DEBIT_NAMES), None)
        cre_i = next((j for j, n in enumerate(names) if n in _CREDIT_NAMES), None)
        if amt_i is None and deb_i is None and cre_i is None:
            continue
        desc_i = next((j for j, n in enumerate(names) if n in _DESC_NAMES), None)
        header_idx, cols = i, {"date": date_i, "amt": amt_i, "deb": deb_i, "cre": cre_i, "desc": desc_i}
        break
    if header_idx is None:
        raise StatementError("We couldn't find the columns we need. The file should have a Date column and an "
                             "Amount column (or Debit and Credit columns).")

    out = []
    for row in rows[header_idx + 1:]:
        if len(row) <= cols["date"]:
            continue
        when = _parse_date(row[cols["date"]])
        if not when:
            continue
        desc = row[cols["desc"]] if cols["desc"] is not None and len(row) > cols["desc"] else ""
        if _TRANSFER.search(desc):
            continue
        amount = None
        if cols["amt"] is not None and len(row) > cols["amt"]:
            amount = _parse_amount(row[cols["amt"]])
        if amount is None:
            credit = _parse_amount(row[cols["cre"]]) if cols["cre"] is not None and len(row) > cols["cre"] else None
            debit = _parse_amount(row[cols["deb"]]) if cols["deb"] is not None and len(row) > cols["deb"] else None
            if credit is None and debit is None:
                continue
            amount = (credit or 0.0) - abs(debit or 0.0)
        if amount != 0:
            out.append((when, amount))
    if len(out) < MIN_TRANSACTIONS:
        raise StatementError("We couldn't read enough transactions from that file. Please export at least two "
                             "months of activity as a CSV.")
    return out


def summarize(txns):
    """Monthly totals and a few ratios. Raises StatementError if there are too few months."""
    buckets = {}
    for when, amount in txns:
        b = buckets.setdefault(when.strftime("%Y-%m"), {"in": 0.0, "out": 0.0, "n": 0})
        b["in" if amount > 0 else "out"] += abs(amount)
        b["n"] += 1
    keys = sorted(buckets)
    # Drop a partial first or last month (far fewer transactions than usual).
    if len(keys) > 3:
        median_n = statistics.median(buckets[k]["n"] for k in keys)
        for edge in (keys[0], keys[-1]):
            if buckets[edge]["n"] < 0.4 * median_n and len(keys) > 3:
                keys.remove(edge)
    if len(keys) < MIN_MONTHS:
        raise StatementError("We need at least two months of activity to see a pattern.")

    months = [{"m": k, "in": round(buckets[k]["in"]), "out": round(buckets[k]["out"]),
               "net": round(buckets[k]["in"] - buckets[k]["out"])} for k in keys]
    ins = [m["in"] for m in months]
    nets = [m["net"] for m in months]
    avg_in = sum(ins) / len(ins)
    volatility = (statistics.pstdev(ins) / avg_in) if avg_in else 0.0
    trend = None
    if len(ins) >= 6:
        recent, prior = sum(ins[-3:]) / 3, sum(ins[-6:-3]) / 3
        trend = round((recent - prior) / prior, 3) if prior else None
    return {
        "n_months": len(months),
        "avg_in": round(avg_in),
        "avg_out": round(sum(m["out"] for m in months) / len(months)),
        "avg_net": round(sum(nets) / len(nets)),
        "min_net": min(nets),
        "negative_months": sum(1 for n in nets if n < 0),
        "volatility": round(volatility, 2),
        "trend": trend,
        "est_annual_deposits": round(avg_in * 12),
        "months": months[-12:],
    }


def suggestions(summary, loan_amount=None, loan_type=None):
    """General observations, at most five, each {'title','detail'}. No numbers beyond the owner's own."""
    out = []
    steady = summary["negative_months"] == 0 and summary["volatility"] < 0.35
    uneven = summary["volatility"] >= 0.5 or summary["negative_months"] >= 2
    annual = summary["est_annual_deposits"] or 0

    if uneven:
        out.append({"title": "Your income comes in uneven waves",
                    "detail": "Money in swings from month to month, or some months run short. A working capital loan "
                              "or line of credit is designed for gaps like this. Ask lenders whether repayment can "
                              "flex with your busy and slow seasons."})
    elif steady:
        out.append({"title": "Your deposits look steady",
                    "detail": "Steady monthly deposits are easier for lenders to underwrite, which can help with a "
                              "longer-term loan."})

    if loan_amount and annual:
        ratio = loan_amount / annual
        if ratio > 0.6:
            out.append({"title": "The amount is large compared with your deposits",
                        "detail": "What you asked for is a big share of a year's deposits. Lenders look closely at "
                                  "that. A smaller amount, or a longer repayment term such as an SBA loan, can make "
                                  "payments easier to carry."})
        elif ratio < 0.1:
            out.append({"title": "The amount is modest for your volume",
                        "detail": "Your request is small next to a year's deposits, which lenders generally view as "
                                  "easier to repay."})

    if loan_type == "equipment" and not uneven:
        out.append({"title": "Equipment loans suit steady cash flow",
                    "detail": "The equipment usually secures the loan, so lenders focus on whether regular income "
                              "can cover the payment."})
    if loan_type == "working_capital" and steady:
        out.append({"title": "You may have options beyond short-term money",
                    "detail": "With steady deposits, ask about longer-term products too. Working capital is often "
                              "repaid quickly, which means larger payments."})

    trend = summary.get("trend")
    if trend is not None and trend <= -0.15:
        out.append({"title": "Deposits dipped recently",
                    "detail": "Money in is lower in the last three months than the three before. Lenders will ask "
                              "why, so be ready to explain."})
    elif trend is not None and trend >= 0.15:
        out.append({"title": "Deposits are trending up",
                    "detail": "Money in is higher in the last three months than the three before, a good sign to "
                              "share with a lender."})

    if summary["avg_net"] > 0:
        out.append({"title": "What's left each month",
                    "detail": "On average about ${:,} is left after money goes out. A new loan payment would come "
                              "out of that, so it helps to keep it comfortably below.".format(summary["avg_net"])})
    return out[:5]
