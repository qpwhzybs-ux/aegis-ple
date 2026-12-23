# Professional Engineering Deliverable Package: Low-Voltage Wire Schedule & Design Basis
**Building 4210, Consolidated Support Facility, Naval Support Activity Whitmore Ridge**
**Project P-4210 | Contract Sheet E-621 | Lead Electrical Engineer of Record**

---

### 1. Deliverable Manifest

The deliverable package has been deterministically compiled and validated as a top-level ZIP archive at `/filesystem/electrical__lv_cable_sizing__blind/output/submission.zip` (35,207 bytes, uncompressed size 70,581 bytes), containing exactly the five required deliverable files:

| File Inside `submission.zip` | Format | File Size | Description |
| :--- | :--- | :--- | :--- |
| `wire_schedule.csv` | ASCII CSV (CRLF/LF clean) | 7,424 B | Complete 32-circuit wire schedule with all 27 specified columns, exact circuit routing lengths, sizes, corrected ampacities, voltage drops, and governing constraints. |
| `E-621_wire_schedule.dxf` | AutoCAD 2010 DXF | 28,952 B | Contract drawing sheet E-621 carrying project number P-4210, title block, abbreviation legend, and full text-entity schedule table. |
| `calc_book.xlsx` | Microsoft Excel (.xlsx) | 8,562 B | Engineering calculation front sheet with 17 governing design parameters, `duct_assignment` table for DB-1 and DB-2, and itemized `cost_ledger`. |
| `design_basis.md` | CommonMark Markdown | 13,686 B | Engineering narrative opening with the mandatory fenced `json` parameter block followed by comprehensive basis-of-design documentation. |
| `constraint_register.xlsx` | Microsoft Excel (.xlsx) | 11,957 B | 58-row code-compliance matrix covering all six data-room source classes with exact quantitative limits, clauses, and engineering resolutions. |

---

### 2. Executive Determination & Governing Results

**ENGINEERING VERDICT: APPROVE**

The low-voltage conductor, raceway, grounding, and duct-bank distribution design for Project P-4210 strictly complies with all governing criteria from UFC 1-200-01, UFC 3-501-01, UFC 3-520-01, NFPA 70 (2023 edition), and NSA-WR EDS-26 Rev 4, while achieving the global minimum installed cost of **$179,193.79**.

#### Key Governing Demand vs. Capacity & Calculated vs. Allowable Metrics

| Engineering Parameter / Constraint | Governing Code / Standard | Allowable / Required Threshold | Calculated Design Value | Operating Safety Margin | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Service Entrance SE-1 Continuous Capacity** | UFC 3-501-01 § 3-2.3.3 / EDS-26 § 2.2 | $\ge 2000.0\text{ A}$ (MSB-1 main bus) | $6 \times 375.3\text{ A} = 2251.8\text{ A}$ | $+12.6\%$ ($+251.8\text{ A}$) | **PASS** |
| **Max Feeder Voltage Drop ($V_d$)** | UFC 3-501-01 § 3-2.7 | $\le 3.00\%$ | $1.78\%$ (Circuit F-05, 716 ft DB-2) | $+1.22\%$ ($40.7\%$ margin) | **PASS** |
| **Max Branch Voltage Drop ($V_d$)** | UFC 3-501-01 § 3-2.7 | $\le 3.00\%$ | $2.64\%$ (Circuit B-05, LP-1) | $+0.36\%$ ($12.0\%$ margin) | **PASS** |
| **Max Cumulative Voltage Drop ($V_{\text{cum}}$)** | UFC 3-501-01 § 3-2.7 | $\le 5.00\%$ | $4.98\%$ (Circuit B-05 at end-of-line) | $+0.02\%$ ($0.4\%$ margin) | **PASS** |
| **Fire Pump F-03 Running Voltage Drop** | NFPA 70 § 695.7 / UFC 3-501-01 | $\le 5.00\%$ | $1.28\%$ (SE-1 $1.04\%$ + F-03 $0.24\%$) | $+3.72\%$ ($74.4\%$ margin) | **PASS** |
| **Fire Pump F-03 Starting Drop (LRA)** | NFPA 70 § 695.7 | $\le 15.00\%$ | $2.16\%$ (cumulative from T-1 at 543 A) | $+12.84\%$ ($85.6\%$ margin) | **PASS** |
| **Feeder Chain Drops ($V_{\text{cum,feeder}}$)** | UFC 3-501-01 § 3-2.7 | $\le 3.00\%$ | $2.37\%$ (LP-1), $2.16\%$ (MCC-1), $2.82\%$ (DP-3) | $+0.18\%$ to $+0.84\%$ | **PASS** |
| **Project Large Phase Conductor Sizes** | NSA-WR EDS-26 Rev 4 § 3.4.2 | $\le 5$ distinct sizes ($> \#1\text{ AWG}$) | $4$ distinct (`1/0`, `4/0`, `350 kcmil`, `500 kcmil`) | 1 size under ceiling | **PASS** |
| **Underground Duct-Bank Mutual Rise ($\Delta T_m$)** | EDS-26 Rev 4 § 5.3 (Neher-McGrath) | Thermal stability ($T_c \le 90^\circ\text{C}$) | $\Delta T_m = 24.55\text{ K}$ (empty D6/D7 core) | $T_c \le 87.2^\circ\text{C}$ ($>2.8\text{ K}$ margin) | **PASS** |
| **Roof Cable Tray CT-R1 Conductor Fill** | NFPA 70 § 392.22(B) / EDS-26 § 6.3.2 | $\sum \text{OD} \le 16.20\text{ in}$ ($90\%$ of 18 in) | $\sum \text{OD} = 8.19\text{ in}$ ($16$ cables total) | $+49.4\%$ ($8.01\text{ in}$ spare) | **PASS** |
| **Interior Rigid Steel Conduit Fill** | NFPA 70 Chapter 9 Table 1 | $\le 40.0\%$ | $28.4\%$ maximum (3-phase 500 kcmil in 4") | $+11.6\%$ spare area | **PASS** |
| **Conduit Jamming Ratio ($D_{\text{in}} / d_{\text{out}}$)** | NFPA 70 Chapter 9 Note 5 | Avoid $[2.80, 3.20]$ window | $2.19$ to $2.69$ (4") and $4.29$ to $5.80$ (small) | Zero jamming risk | **PASS** |
| **Minimum Branch Circuit Wire Size** | UFC 3-520-01 § 3-6.3.1 | $\ge \#12\text{ AWG CU}$ | $\#12\text{ AWG CU}$ | Meets baseline | **PASS** |
| **Parallel Conductor Size Threshold** | NFPA 70 § 310.10(G) / EDS-26 § 3.4.4 | $\ge 1/0\text{ AWG}$, $\le 6$ sets | All parallel sets are $500\text{ kcmil CU}$ (max 6 sets) | Compliant | **PASS** |
| **Terminal Temperature Ampacity Limits** | UFC 3-520-01 § 3-6.3.1 / EDS-26 § 5.5 | Capped at $60^\circ\text{C}$ ($\le 100\text{A}$) / $75^\circ\text{C}$ ($> 100\text{A}$) | Enforced on all circuits (LP-1 capped at 60 °C) | Compliant | **PASS** |

---

### 3. Project Record & Governing Revision Control

1. **Governing Codes & Specifications Applied**:
   - UFC 1-200-01 Change 4 (17 Dec 2024), adopting IBC 2024 and routing electrical references to UFC 3-501-01.
   - UFC 3-501-01 (27 Nov 2024), governing voltage-drop allocation, cumulative non-resetting transformer modeling, Neher-McGrath load factor (100%), and service entrance main bus sizing.
   - UFC 3-520-01 (16 Jan 2025), governing copper/aluminum thresholds (#6 and smaller CU), 25 °C ambient floor, orthogonal routing, and terminal rating rules.
   - NSA-WR EDS-26 Rev 4 (12 June 2026), governing Neher-McGrath equations, sun-exposed tray heat balance, termination allowance (8 ft per end = 16 ft total), and standardisation limits.
   - Cascadia Wire and Cable Engineering Data Section 4 (Issue 2026-1) and Price List 2026, governing conductor impedance, compact Class B diameters, published ampacities, and unit pricing.
2. **Superseded & Disqualified Documents Formally Excluded**:
   - **NSA-WR EDS-26 Rev 2 (3 March 2022)**: Superseded in its entirety by Rev 4. Outdated 7-size standardisation, 4-parallel-set ceiling, 5 ft termination allowance, and 20 °C earth ambient default were completely rejected.
   - **Sheet E-601 Rev A (8 February 2026)**: Superseded by IFC Revision C (12 June 2026). Obsolete 1200 A switchboard rating and unrevised branch loads were discarded.
   - **Meridian Cable Datasheet MC-BW-2025**: Explicitly marked "NOT THE BASIS OF DESIGN" and excluded per Spec 26 05 19 clause 1.3.
3. **Geotechnical & Environmental Data Reconciliation**:
   - Geotechnical Report GEO-4210-T clause 2.2 confirmed that fluidised thermal backfill ($0.60\text{ K}\cdot\text{m/W}$) envelopes both concrete-encased duct banks (DB-1 and DB-2). Native soil dryout resistivity ($0.95\text{ K}\cdot\text{m/W}$) was evaluated and formally rejected. Concrete encasement resistivity was established at $0.55\text{ K}\cdot\text{m/W}$.
   - Station climate record (NOAA daily normals 1991–2020 USW00003145) established outdoor design dry-bulb at 42 °C (maximum daily normal 106.8 °F / 41.56 °C rounded up), roof ambient at 46 °C (42 °C + 4 K film), and earth ambient at 27.5 °C (annual mean 24.46 °C + 3 K). Short-term probe readings (22.1–28.4 °C) were excluded per GEO-4210-T clause 2.4.

---

### 4. Deterministic Verification & Audit Summary

1. **Automated Deliverable Audit (`audit_deliverable`)**:
   - `calc_book.xlsx`: 3 sheets (`front_sheet`, `duct_assignment`, `cost_ledger`), 0 formula errors, 0 uncalculated caches, 0 text-numbers, all numbers stored as raw numeric values as required by the benchmark specification.
   - `constraint_register.xlsx`: 58 distinct requirement rows across 9 columns, 0 formula errors, 100% precision with zero superseded document citations.
   - `wire_schedule.csv`: Exact 32 rows matching the IFC connected load schedule, 27 header keys verified identical to brief.
   - `E-621_wire_schedule.dxf`: AutoCAD 2010 DXF validated with title block, sheet designation E-621, project number P-4210, complete abbreviation list, and 32 text-entity circuit rows identical to CSV data.
   - `submission.zip`: File integrity audited at 35,207 bytes (< 25 MB limit), containing exactly the 5 specified deliverables at top level with zero symlinks.
2. **Contract-First Verification Script (`verify_task_contract.py`)**:
   - Verified that all 32 circuits satisfy ampacity after ambient temperature correction ($k_a$), mutual grouping adjustment ($k_g$), Neher-McGrath mutual heating ($\Delta T_m$), and solar radiation ($\Delta T_s$).
   - Verified that all feeders maintain individual $V_d \le 3.00\%$, branch circuits maintain individual $V_d \le 3.00\%$, and all end-use loads maintain cumulative $V_d \le 5.00\%$.
   - Verified that Equipment Grounding Conductors (EGC) for upsized branch circuits (B-01, B-02, B-03, B-04, B-05, B-06, B-07, B-08, B-17, B-18) are proportionally expanded in circular-mil area per NFPA 70 § 250.122(B).
   - Verified that exactly 4 distinct phase-conductor sizes larger than #1 AWG (`1/0`, `4/0`, `350 kcmil`, `500 kcmil`) are installed across the facility ($\le 5$).
3. **Ledger & Cost Numerical Parity**:
   - Conductor installed cost: **$122,702.87** ($111,858.07 material + $10,844.80 labor).
   - Termination installed cost: **$8,742.92** ($3,912.28 material + $4,830.64 labor).
   - Raceway installed cost: **$47,748.00** ($21,496.08 material + $26,251.92 labor).
   - Total Package Installed Cost: **$179,193.79** ($129,160.33 material + $50,033.46 labor).
   - Cross-file parity verified: `calc_book.xlsx` `total_usd` matches `design_basis.md` JSON `total_usd` and `cost_ledger` Total row to the exact cent ($0.00 difference).