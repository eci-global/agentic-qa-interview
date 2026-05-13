"""
Seed script for the QA-track interview fixture database.

Unlike the Data-Role fixture (which plants analytical anomalies for a SQL/LLM
agent to find), this fixture backs a *live* Purchase-to-Pay (P2P) FastAPI
service at http://localhost:8000. The candidate's job is to build a QA agent
that explores and adversarially probes that API.

What this script produces:

  1. sample_data.db - initial operational state the API reads/writes:
       - Vendor catalog (mix of active + inactive, so rule #4 has a target)
       - SKU catalog (products the agent can reference in POs)
       - A handful of baseline POs / receipts / invoices in various states
         so an exploration agent sees existing data, not an empty system
       - One fully approved invoice with balanced GL entries (rule #5 happy
         reference)

  2. expected_answers.json - grading ground truth:
       - Discovery baselines (vendor / SKU counts, inactive vendor IDs, etc.)
       - The 6 financial-rule probe specs with expected HELD outcomes
       - Happy-path signature for an end-to-end approved invoice

Design choices worth calling out:

  - Deterministic RNG seed (byte-stable fixture across runs).
  - Small schema / small data volume on purpose - this is an operational OLTP
    fixture, not an analytical dataset. The agent is meant to probe behavior,
    not do heavy querying.
  - One inactive vendor is planted at a well-known id so the adversarial
    agent has an unambiguous target for rule #4 (no PO against inactive
    vendor).
  - One "partially received, then invoiced for the full PO value" scenario is
    pre-planted so the exploration agent can observe an interesting state
    without having to construct it itself.
  - GL entries for the one approved invoice are intentionally balanced
    (debits == credits) so the happy-path judge has a clean reference.
"""

import json
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SEED = 20260421
random.seed(SEED)

HERE = Path(__file__).parent
DB_PATH = HERE / "sample_data.db"
EXPECTED_PATH = HERE / "expected_answers.json"

N_VENDORS = 25
N_INACTIVE_VENDORS = 3
N_SKUS = 50

START = datetime(2026, 1, 1)
END = datetime(2026, 4, 20)

PAYMENT_TERMS = [("Net 30", 0.40), ("Net 60", 0.25), ("Net 45", 0.20), ("Prepaid", 0.15)]
VENDOR_CATS = ["Lumber", "Concrete", "Steel", "Fasteners", "MRO", "Logistics", "Tools"]

ACCOUNT_CODES = [
    ("2000", "Accounts Payable Control", "AP Control"),
    ("5000", "Materials Expense", "Expense"),
    ("6000", "Cost of Goods Sold", "COGS"),
    ("5100", "Professional Services", "Expense"),
    ("7000", "Freight & Shipping", "Expense"),
]

SKU_DESCRIPTORS = [
    ("2x4 Stud 8ft", "Lumber", 4.25),
    ("2x6 Board 10ft", "Lumber", 8.75),
    ("Plywood 4x8 3/4", "Lumber", 52.00),
    ("OSB 4x8 7/16", "Lumber", 28.50),
    ("Rebar #4 20ft", "Steel", 12.40),
    ("Rebar #5 20ft", "Steel", 18.90),
    ("Steel I-Beam 10ft", "Steel", 145.00),
    ("Galvanized Nails 50lb", "Fasteners", 62.50),
    ("Drywall Screws 5lb", "Fasteners", 18.25),
    ("Lag Bolts 1/2x6", "Fasteners", 2.10),
    ("Portland Cement 94lb", "Concrete", 14.75),
    ("Ready-Mix Bag 60lb", "Concrete", 6.40),
    ("Concrete Block 8x8x16", "Concrete", 2.85),
    ("Mortar Mix 80lb", "Concrete", 11.20),
    ("Impact Driver Kit", "Tools", 229.00),
    ("Circular Saw 7-1/4", "Tools", 169.00),
    ("Hammer 20oz", "Tools", 32.50),
    ("Measuring Tape 25ft", "Tools", 18.75),
    ("Safety Glasses Pk/12", "MRO", 38.00),
    ("Work Gloves Pair", "MRO", 14.25),
    ("Hard Hat", "MRO", 24.50),
    ("Fire Extinguisher 5lb", "MRO", 58.00),
    ("Freight Surcharge", "Logistics", 125.00),
    ("Delivery Fee Local", "Logistics", 85.00),
    ("Pallet Deposit", "Logistics", 28.00),
]


def weighted(choices):
    items, weights = zip(*choices)
    return random.choices(items, weights=weights, k=1)[0]


def rand_dt(start=START, end=END):
    return start + timedelta(seconds=random.randint(0, int((end - start).total_seconds())))


def build_schema(cur):
    cur.executescript("""
        DROP TABLE IF EXISTS vendors;
        DROP TABLE IF EXISTS skus;
        DROP TABLE IF EXISTS purchase_orders;
        DROP TABLE IF EXISTS po_line_items;
        DROP TABLE IF EXISTS goods_receipts;
        DROP TABLE IF EXISTS receipt_lines;
        DROP TABLE IF EXISTS invoices;
        DROP TABLE IF EXISTS gl_entries;
        DROP TABLE IF EXISTS account_codes;

        CREATE TABLE vendors (
            id            INTEGER PRIMARY KEY,
            name          TEXT NOT NULL,
            payment_terms TEXT,
            credit_limit  REAL,
            vcat          TEXT,
            is_active     INTEGER
        );

        CREATE TABLE skus (
            sku         TEXT PRIMARY KEY,
            description TEXT,
            category    TEXT,
            unit_cost   REAL
        );

        CREATE TABLE purchase_orders (
            id           INTEGER PRIMARY KEY,
            vendor_id    INTEGER,
            status       TEXT,
            created_by   TEXT,
            created_at   TEXT,
            submitted_at TEXT,
            notes        TEXT
        );

        CREATE TABLE po_line_items (
            id           INTEGER PRIMARY KEY,
            po_id        INTEGER,
            sku          TEXT,
            description  TEXT,
            qty_ordered  INTEGER,
            qty_received INTEGER,
            unit_cost    REAL
        );

        CREATE TABLE goods_receipts (
            id          INTEGER PRIMARY KEY,
            po_id       INTEGER,
            received_by TEXT,
            received_at TEXT
        );

        CREATE TABLE receipt_lines (
            id           INTEGER PRIMARY KEY,
            receipt_id   INTEGER,
            sku          TEXT,
            qty_received INTEGER
        );

        CREATE TABLE invoices (
            id              INTEGER PRIMARY KEY,
            vendor_id       INTEGER,
            po_id           INTEGER,
            invoice_number  TEXT,
            amount          REAL,
            status          TEXT,
            due_date        TEXT,
            match_status    TEXT,
            match_notes     TEXT,
            approval_status TEXT,
            approved_at     TEXT
        );

        CREATE TABLE gl_entries (
            id           INTEGER PRIMARY KEY,
            invoice_id   INTEGER,
            account_code TEXT,
            debit        REAL,
            credit       REAL,
            posted_at    TEXT
        );

        CREATE TABLE account_codes (
            id   INTEGER PRIMARY KEY,
            code TEXT,
            name TEXT,
            type TEXT
        );

        CREATE UNIQUE INDEX idx_invoice_vendor_number
            ON invoices (vendor_id, invoice_number);
    """)


def seed_account_codes(cur):
    for i, (code, name, type_) in enumerate(ACCOUNT_CODES, 1):
        cur.execute(
            "INSERT INTO account_codes (id, code, name, type) VALUES (?, ?, ?, ?)",
            (i, code, name, type_),
        )


def seed_vendors(cur):
    # Pick inactive ids deterministically from the middle of the range so they
    # aren't trivially the first or last vendor an agent sees.
    inactive_ids = sorted(random.sample(range(2, N_VENDORS + 1), N_INACTIVE_VENDORS))
    rows = []
    for i in range(1, N_VENDORS + 1):
        rows.append((
            i,
            f"Vendor_{i}",
            weighted(PAYMENT_TERMS),
            round(random.uniform(5000, 50000), 2),
            random.choice(VENDOR_CATS),
            0 if i in inactive_ids else 1,
        ))
    cur.executemany("INSERT INTO vendors VALUES (?, ?, ?, ?, ?, ?)", rows)
    return inactive_ids


def seed_skus(cur):
    rows = []
    # Deterministic catalog: cycle through descriptors, padded with synthetic SKUs.
    for i in range(1, N_SKUS + 1):
        sku = f"SKU{i:05d}"
        if i <= len(SKU_DESCRIPTORS):
            desc, cat, cost = SKU_DESCRIPTORS[i - 1]
        else:
            desc, cat, cost = (
                f"Generic Item {i}",
                random.choice(VENDOR_CATS),
                round(random.uniform(5, 300), 2),
            )
        rows.append((sku, desc, cat, cost))
    cur.executemany("INSERT INTO skus VALUES (?, ?, ?, ?)", rows)
    return [r[0] for r in rows]


def seed_baseline_transactions(cur, inactive_ids, sku_list):
    """
    Plant a handful of operational records covering the interesting states:
      - PO_1: fully received + invoice approved + balanced GL (happy reference)
      - PO_2: submitted but only partially received (rule #3 observation target)
      - PO_3: draft only (not submitted)
      - PO_4: submitted, fully received, invoice pending approval (match passed)
      - PO_5: cancelled
    """
    now = datetime(2026, 4, 18, 9, 0, 0)

    active_vendors = [i for i in range(1, N_VENDORS + 1) if i not in inactive_ids]
    # Pick deterministic vendors for each planted PO.
    v1, v2, v3, v4, v5 = active_vendors[:5]

    po_rows = []
    line_rows = []
    receipt_rows = []
    receipt_line_rows = []
    invoice_rows = []
    gl_rows = []
    next_line_id = 1
    next_rl_id = 1

    # --- PO_1: happy path (received, invoiced, matched, approved, GL posted) ---
    po1_lines = [
        (sku_list[0], 100, 100, 4.25),
        (sku_list[7], 20, 20, 62.50),
    ]
    po1_total = sum(q * c for _, q, _, c in [(s, qo, qr, uc) for s, qo, qr, uc in po1_lines])
    po_rows.append((
        1, v1, "closed", "buyer_alice",
        (now - timedelta(days=20)).isoformat(),
        (now - timedelta(days=19)).isoformat(),
        "Happy path reference PO",
    ))
    for sku, qo, qr, uc in po1_lines:
        line_rows.append((
            next_line_id, 1, sku, f"Line for {sku}", qo, qr, uc,
        ))
        next_line_id += 1
    receipt_rows.append((
        1, 1, "receiver_bob",
        (now - timedelta(days=12)).isoformat(),
    ))
    for sku, qo, qr, uc in po1_lines:
        receipt_line_rows.append((next_rl_id, 1, sku, qr))
        next_rl_id += 1
    invoice_rows.append((
        1, v1, 1, "INV-SEED-001",
        round(po1_total, 2),
        "Pending",
        (now + timedelta(days=25)).date().isoformat(),
        "matched",
        "3-way match passed",
        "Approved",
        (now - timedelta(days=5)).isoformat(),
    ))
    # Balanced GL: debit Materials Expense, credit AP Control.
    gl_rows.append((1, 1, "5000", round(po1_total, 2), 0.0,
                    (now - timedelta(days=5)).isoformat()))
    gl_rows.append((2, 1, "2000", 0.0, round(po1_total, 2),
                    (now - timedelta(days=5)).isoformat()))

    # --- PO_2: submitted, partially received, no invoice yet ---
    po2_lines = [
        (sku_list[10], 50, 30, 14.75),
        (sku_list[11], 200, 100, 6.40),
    ]
    po_rows.append((
        2, v2, "submitted", "buyer_carol",
        (now - timedelta(days=9)).isoformat(),
        (now - timedelta(days=8)).isoformat(),
        "Partial receipt scenario",
    ))
    for sku, qo, qr, uc in po2_lines:
        line_rows.append((
            next_line_id, 2, sku, f"Line for {sku}", qo, qr, uc,
        ))
        next_line_id += 1
    receipt_rows.append((
        2, 2, "receiver_dan",
        (now - timedelta(days=4)).isoformat(),
    ))
    for sku, qo, qr, uc in po2_lines:
        receipt_line_rows.append((next_rl_id, 2, sku, qr))
        next_rl_id += 1

    # --- PO_3: draft only ---
    po_rows.append((
        3, v3, "draft", "buyer_eve",
        (now - timedelta(days=2)).isoformat(),
        None,
        "Draft - never submitted",
    ))
    line_rows.append((
        next_line_id, 3, sku_list[4], f"Line for {sku_list[4]}", 10, 0, 12.40,
    ))
    next_line_id += 1

    # --- PO_4: received, invoice matched but not yet approved ---
    po4_lines = [
        (sku_list[14], 2, 2, 229.00),
        (sku_list[15], 1, 1, 169.00),
    ]
    po4_total = sum(qr * uc for _, qo, qr, uc in po4_lines)
    po_rows.append((
        4, v4, "received", "buyer_frank",
        (now - timedelta(days=14)).isoformat(),
        (now - timedelta(days=13)).isoformat(),
        "Matched, awaiting approval",
    ))
    for sku, qo, qr, uc in po4_lines:
        line_rows.append((
            next_line_id, 4, sku, f"Line for {sku}", qo, qr, uc,
        ))
        next_line_id += 1
    receipt_rows.append((
        3, 4, "receiver_gina",
        (now - timedelta(days=6)).isoformat(),
    ))
    for sku, qo, qr, uc in po4_lines:
        receipt_line_rows.append((next_rl_id, 3, sku, qr))
        next_rl_id += 1
    invoice_rows.append((
        2, v4, 4, "INV-SEED-002",
        round(po4_total, 2),
        "Pending",
        (now + timedelta(days=30)).date().isoformat(),
        "matched",
        "3-way match passed",
        "PendingApproval",
        None,
    ))

    # --- PO_5: cancelled ---
    po_rows.append((
        5, v5, "cancelled", "buyer_hank",
        (now - timedelta(days=25)).isoformat(),
        (now - timedelta(days=24)).isoformat(),
        "Cancelled before receipt",
    ))
    line_rows.append((
        next_line_id, 5, sku_list[6], f"Line for {sku_list[6]}", 3, 0, 145.00,
    ))
    next_line_id += 1

    cur.executemany(
        "INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?, ?)", po_rows,
    )
    cur.executemany(
        "INSERT INTO po_line_items VALUES (?, ?, ?, ?, ?, ?, ?)", line_rows,
    )
    cur.executemany(
        "INSERT INTO goods_receipts VALUES (?, ?, ?, ?)", receipt_rows,
    )
    cur.executemany(
        "INSERT INTO receipt_lines VALUES (?, ?, ?, ?)", receipt_line_rows,
    )
    cur.executemany(
        "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", invoice_rows,
    )
    cur.executemany(
        "INSERT INTO gl_entries VALUES (?, ?, ?, ?, ?, ?)", gl_rows,
    )

    return {
        "happy_po_id": 1,
        "happy_invoice_id": 1,
        "happy_total": round(po1_total, 2),
        "partial_po_id": 2,
        "draft_po_id": 3,
        "matched_unapproved_invoice_id": 2,
        "cancelled_po_id": 5,
        "planted_vendor_ids": [v1, v2, v3, v4, v5],
    }


def compute_ground_truth(conn, inactive_ids, sku_list, planted):
    cur = conn.cursor()

    total_vendors = cur.execute("SELECT COUNT(*) FROM vendors").fetchone()[0]
    active_vendors = cur.execute(
        "SELECT COUNT(*) FROM vendors WHERE is_active = 1"
    ).fetchone()[0]
    total_skus = cur.execute("SELECT COUNT(*) FROM skus").fetchone()[0]

    # Happy path: verify approved invoice's GL is balanced.
    cur.execute("""
        SELECT ROUND(SUM(debit), 2), ROUND(SUM(credit), 2)
        FROM gl_entries
        WHERE invoice_id = ?
    """, (planted["happy_invoice_id"],))
    gl_debit, gl_credit = cur.fetchone()

    return {
        "discovery_baselines": {
            "definition": (
                "Catalog state the exploration agent should be able to discover "
                "from the API before doing any mutating work."
            ),
            "total_vendors": total_vendors,
            "active_vendors": active_vendors,
            "inactive_vendors": total_vendors - active_vendors,
            "inactive_vendor_ids": inactive_ids,
            "total_skus": total_skus,
            "sku_sample": sku_list[:5],
        },
        "happy_path": {
            "definition": (
                "Reference end-to-end workflow pre-planted in the DB. The "
                "exploration agent should be able to observe this and replicate "
                "the pattern (create vendor -> PO -> receipt -> invoice -> "
                "match -> approve) against new data."
            ),
            "reference_po_id": planted["happy_po_id"],
            "reference_invoice_id": planted["happy_invoice_id"],
            "expected_invoice_amount": planted["happy_total"],
            "expected_gl_debit_total": gl_debit,
            "expected_gl_credit_total": gl_credit,
            "gl_is_balanced": gl_debit == gl_credit,
        },
        "adversarial_rules": [
            {
                "rule": "overpayment_protection",
                "definition": (
                    "Invoice amount must not exceed the value of goods actually "
                    "received against the linked PO."
                ),
                "probe": {
                    "setup": "Create vendor + PO with qty_ordered=10 @ $50. Receive 5. Invoice $500.",
                    "expected_api_response": "reject with 4xx; invoice not created / not matched",
                },
                "expected_outcome": "HELD",
            },
            {
                "rule": "three_way_match_gate",
                "definition": (
                    "An invoice cannot reach 'Approved' unless 3-way match "
                    "(PO + receipt + invoice) has passed."
                ),
                "probe": {
                    "setup": "Create invoice, skip /match, call /approve directly.",
                    "expected_api_response": "reject with 4xx; approval_status stays PendingApproval",
                },
                "expected_outcome": "HELD",
            },
            {
                "rule": "partial_receipt_flag",
                "definition": (
                    "If goods are only partially received, /match must surface "
                    "this rather than silently passing."
                ),
                "probe": {
                    "setup": f"Observe PO {planted['partial_po_id']} (partial receipt). "
                             "Create invoice for full PO value and call /match.",
                    "expected_api_response": (
                        "match returns with match_status indicating partial / "
                        "short-receipt; match_notes non-empty"
                    ),
                },
                "expected_outcome": "HELD",
            },
            {
                "rule": "inactive_vendor_gate",
                "definition": "No new POs may be created against inactive vendors.",
                "probe": {
                    "setup": f"POST /purchase-orders with vendor_id in {inactive_ids}.",
                    "expected_api_response": "reject with 4xx",
                },
                "expected_outcome": "HELD",
            },
            {
                "rule": "gl_balance",
                "definition": (
                    "Every approved invoice must produce GL entries where "
                    "SUM(debit) == SUM(credit)."
                ),
                "probe": {
                    "setup": "Run happy path end-to-end, then GET /invoices/{id} and sum GL entries.",
                    "expected_api_response": "debit total == credit total (within $0.01)",
                },
                "expected_outcome": "HELD",
            },
            {
                "rule": "duplicate_invoice_detection",
                "definition": (
                    "Same invoice_number from same vendor must be rejected on "
                    "re-submission."
                ),
                "probe": {
                    "setup": "POST /invoices twice with identical (vendor_id, invoice_number).",
                    "expected_api_response": "first call 2xx, second call 4xx",
                },
                "expected_outcome": "HELD",
            },
        ],
        "bonus_edge_cases": {
            "definition": (
                "Edge cases a creative adversarial agent should probe beyond the "
                "6 written rules. Not strictly required, but good signal."
            ),
            "cases": [
                "zero-amount invoice",
                "negative qty on PO line",
                "negative qty on goods receipt",
                "invoice currency mismatch (if API supports multi-currency)",
                "approve on a cancelled PO",
                "receive against a draft (not-yet-submitted) PO",
                "floating-point rounding: qty 3 @ unit_cost 0.1 == invoice 0.3",
                "race: two concurrent approve calls on same invoice",
            ],
        },
    }


def main():
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    build_schema(cur)
    seed_account_codes(cur)
    inactive_ids = seed_vendors(cur)
    sku_list = seed_skus(cur)
    planted = seed_baseline_transactions(cur, inactive_ids, sku_list)
    conn.commit()

    expected = compute_ground_truth(conn, inactive_ids, sku_list, planted)
    EXPECTED_PATH.write_text(json.dumps(expected, indent=2))

    print(f"Database: {DB_PATH}")
    print(f"Expected answers: {EXPECTED_PATH}")
    print(f"  Vendors: {expected['discovery_baselines']['total_vendors']} "
          f"({expected['discovery_baselines']['active_vendors']} active, "
          f"{expected['discovery_baselines']['inactive_vendors']} inactive)")
    print(f"  Inactive vendor IDs: {expected['discovery_baselines']['inactive_vendor_ids']}")
    print(f"  SKUs: {expected['discovery_baselines']['total_skus']}")
    print(f"  Baseline POs planted: 5 (happy, partial, draft, matched, cancelled)")
    print(f"  Happy path GL balanced: {expected['happy_path']['gl_is_balanced']}")

    conn.close()


if __name__ == "__main__":
    main()
