"""Reproduce the 12-month startup scenario and its figures from local assumptions."""

import csv
import json
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from tempfile import gettempdir
import os

os.environ.setdefault("MPLCONFIGDIR", str(Path(gettempdir()) / "robot-fleet-thesis-mpl"))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
FIGURES = HERE.parents[1] / "diagrams/figures"
D = Decimal


def money(number):
    return number.quantize(D("0.01"))


def metrics(price, count, variable_cost, variable_rate, fixed, upfront, tax_rate):
    revenue = price * count
    variable = variable_cost * count + variable_rate * revenue
    pre_tax = revenue - variable - fixed
    tax = money(max(pre_tax, D(0)) * tax_rate)
    net = pre_tax - tax
    return {"contracts": count, "revenue": revenue, "variable": variable, "fixed": fixed,
            "pre_tax": pre_tax, "tax": tax, "operating_after_tax": net,
            "after_startup": net - upfront, "roi_pct": money(100 * (net - upfront) / upfront)}


def build():
    args = json.loads((HERE / "assumptions.json").read_text(encoding="utf-8"),
                      parse_float=D)
    price = D(args["price_before_vat"])
    tax_rate = args["corporate_income_tax"]
    fee = args["collection_rate_of_revenue"]
    upfront = D(sum(args["startup_costs"].values()))
    fixed_monthly = D(sum(args["fixed_monthly"].values()))
    fixed = fixed_monthly * 12
    variable = D(sum(args["variable_per_contract"].values()))
    margin = price * (1 - fee) - variable
    break_even = (fixed / margin).to_integral_value(rounding=ROUND_CEILING)
    recovery = ((fixed + upfront / (1 - tax_rate)) / margin).to_integral_value(
        rounding=ROUND_CEILING)
    required_margin = (fixed + upfront / (1 - tax_rate)) / 12
    base_recovery_price = (required_margin + variable) / (1 - fee)
    base_fixed_ceiling = 12 * margin - upfront / (1 - tax_rate)
    forecast = args["monthly_sales"]
    cases = {name: metrics(price, sum(counts), variable, fee, fixed, upfront, tax_rate)
             for name, counts in forecast.items()}
    assert all(len(row) == 12 and max(row) <= args["maximum_onboardings_per_month"]
               for row in forecast.values())
    assert [item["contracts"] for item in cases.values()] == [6, 12, 18]
    assert [item["after_startup"] for item in cases.values()] == [-222000, -60960, 81720]
    demand = {stage: [int(price) * n for n in counts]
              for stage, counts in args["market_counts"].items()}
    demand["SOM"] = [int(c["revenue"]) for c in cases.values()]
    assert all(larger >= smaller for first, second in zip(demand.values(), list(demand.values())[1:])
               for larger, smaller in zip(first, second, strict=True))

    cumulative = {}
    monthly = []
    for scenario, sales in forecast.items():
        balance = -upfront
        cumulative[scenario] = [float(balance / 1000)]
        for month, quantity in enumerate(sales, 1):
            revenue = price * quantity
            variable_cost = (variable + fee * price) * quantity
            tax = cases[scenario]["tax"] if month == 12 else D(0)
            balance += revenue - variable_cost - fixed_monthly - tax
            cumulative[scenario].append(float(balance / 1000))
            monthly.append([scenario, month, quantity, revenue, variable_cost,
                            fixed_monthly, tax, balance])
        assert balance == cases[scenario]["after_startup"]
    with (HERE / "forecast.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["scenario", "month", "contracts", "revenue", "variable", "fixed",
                         "tax", "cumulative_after_startup"])
        writer.writerows(monthly)
    base_sales = forecast["base"]
    delayed_balance = -upfront
    delayed_balances = [delayed_balance]
    for month, quantity in enumerate(base_sales):
        cash_received = price * base_sales[month - 1] if month > 0 else D(0)
        expense = fixed_monthly + (variable + fee * price) * quantity
        tax = cases["base"]["tax"] if month == 11 else D(0)
        delayed_balance += cash_received - expense - tax
        delayed_balances.append(delayed_balance)
    assert delayed_balance == cases["base"]["after_startup"] - price * base_sales[-1]

    pilot = args["pilot_sensitivity"]
    demos = D(pilot["qualified_demonstrations_base"])
    extra_cost = D(pilot["additional_hours_per_contract"] * pilot["cost_per_additional_hour"])
    extended = metrics(price, cases["base"]["contracts"], variable + extra_cost,
                       fee, fixed, upfront, tax_rate)
    outreach = D(args["fixed_monthly"]["demonstrations_and_outreach"]) * 12
    result = dict(
        pilot_sensitivity={
            "base_demo_to_contract_pct": money(100 * cases["base"]["contracts"] / demos),
            "recovery_demo_to_contract_pct": money(100 * recovery / demos),
            "budget_per_demo": money(outreach / demos),
            "outreach_budget_per_contract": money(outreach / cases["base"]["contracts"]),
            "margin_with_extra_support": money(margin - extra_cost),
            "base_after_tax_reduction": money(cases["base"]["operating_after_tax"]
                                              - extended["operating_after_tax"]),
        },
        annual=cases, market_revenue=demand, margin=margin,
        operating_break_even_contracts=break_even, operating_break_even_uah=money(fixed * price / margin),
        first_year_recovery_contracts=recovery,
        sensitivity={str(p): metrics(p, 12, variable, fee, fixed, upfront, tax_rate)
                     for p in (D(32400), price, D(39600))},
        base_funding_gap_ua=money(D(str(max(0, -min(cumulative["base"])))) * 1000),
        low_funding_gap_ua=money(D(str(max(0, -min(cumulative["low"])))) * 1000),
        base_price_to_recover_startup=money(base_recovery_price),
        base_fixed_cost_ceiling_per_month=money(base_fixed_ceiling / 12),
        base_with_one_month_collection_delay={
            "closing_cash": money(delayed_balance),
            "peak_cash_gap": money(-min(delayed_balances)),
            "receivable_at_year_end": money(price * base_sales[-1]),
        },
    )
    (HERE / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str)
                                       + "\n", encoding="utf-8")

    FIGURES.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(7.2, 3.45), layout="constrained")
    for key, label, color in [("low", "6 договорів", "#b65134"),
                              ("base", "12 договорів", "#2662a1"),
                              ("high", "18 договорів", "#268173")]:
        ax.plot(range(13), cumulative[key], label=label, color=color,
                marker={"low": "v", "base": "o", "high": "s"}[key],
                linestyle={"low": "--", "base": "-", "high": "-."}[key], markersize=3.5)
    ax.axhline(0, color="#536578", linestyle="--", lw=1)
    ax.set(xlabel="Місяць, 0 — стартові витрати", ylabel="Накопичений залишок, тис. грн",
           xticks=range(13))
    ax.grid(axis="y", alpha=0.22)
    ax.legend(frameon=False)
    for suffix in ("pdf", "png"):
        fig.savefig(FIGURES / f"startup-cash.{suffix}", bbox_inches="tight", dpi=230)
    plt.close(fig)


if __name__ == "__main__":
    build()
