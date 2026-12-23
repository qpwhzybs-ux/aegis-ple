### 1. Deliverable Manifest

The deliverable package has been deterministically verified and built at `/filesystem/final_batch4__mechanical_task3_ct_heat_lcc__blind/output/submission.zip` (82,975 bytes). It contains all eight required files:

| File Path in Archive | Format | Description |
|---|---|---|
| `CT_SCHEDULE_CUP.dxf` | AutoCAD DXF (AC1024) | Schedule and roof layout for Courthouse Central Utility Plant (4 cells, plan coordinates) |
| `CT_SCHEDULE_ANNEX.dxf` | AutoCAD DXF (AC1024) | Schedule and roof layout for Data Annex Plant (4 cells, plan coordinates) |
| `CT_SCHEDULE_LAB.dxf` | AutoCAD DXF (AC1024) | Schedule and roof layout for Laboratory Wing Plant (3 cells, plan coordinates) |
| `CT_CALC_CUP.xlsx` | Microsoft Excel (.xlsx) | 5-sheet engineering calculation workbook for CUP (180 scenario bins, 8,760 hours) |
| `CT_CALC_ANNEX.xlsx` | Microsoft Excel (.xlsx) | 5-sheet engineering calculation workbook for ANNEX (180 scenario bins, 8,760 hours) |
| `CT_CALC_LAB.xlsx` | Microsoft Excel (.xlsx) | 5-sheet engineering calculation workbook for LAB (180 scenario bins, 8,760 hours) |
| `constraint_register.csv` | Comma-Separated Values | 59 binding project requirements spanning all criteria, standards, specs, and addenda |
| `design_basis.md` | Markdown Text | PE design basis stating governing constraints, relative margins, and conflict resolutions |

---

### 2. Executive Determination & Governing Engineering Results

**Determination:** `APPROVE` — All three replacement plants satisfy 100% of applicable hard constraints across all load cases and scenario bins, while maximizing life-cycle Net Savings relative to the 10 CFR Part 436 basic design.

#### Governing Plant Selections and Performance Summary Table

| Metric / Parameter | Units | CUP Plant | ANNEX Plant | LAB Plant | Governing Code / Authority |
|---|:---:|:---:|:---:|:---:|---|
| **Chillers Served** | — | 2 x York YT (CH-A) | 2 x Trane CVHE (CH-B) | 3 x York YT (CH-C) | M-601 / VD-03 |
| **Design Block Load** | tons | 820.0 | 880.0 | 1,070.0 | M-603 |
| **Installed Cells / Model** | — | 4 x CTX-0600-S | 4 x CTX-0600-S | 3 x CTX-0900-H | VD-01 / PBS-P100 §5.3.2.3 |
| **Cell Materials / Eliminator** | — | SS-304 / DE-2 | SS-304 / DE-2 | SS-304 / DE-2 | PBS-P100 §5.3.3.11 / Spec 23 65 00 |
| **Total Condenser Water Flow** | gpm | 1,900.0 | 1,800.0 | 2,100.0 | VD-01 / VD-03 / DC-02 §6.2 |
| **Flow per Cell** (All Cells) | gpm | 475.0 (WFRR 0.792) | 450.0 (WFRR 0.750) | 700.0 (WFRR 0.778) | YorkCalc Limits [0.75, 1.25] |
| **Design Outdoor Wet Bulb** | °F | 80.0 (75.0 + 5.0) | 80.0 (75.0 + 5.0) | 80.0 (75.0 + 5.0) | UFC 3-410-01 §2-4.2.4 |
| **Design CWS Achieved** | °F | 85.54 (Sch. 86.0) | 85.69 (Sch. 86.0) | 86.12 (Sch. 87.0) | DC-02 §6.9 / YorkCalc |
| **Design Range / Approach** | °F | 12.00 / 5.54 | 13.59 / 5.69 | 13.43 / 6.12 | DC-02 §5.5 |
| **Reset Schedule (Floor / Offset)** | °F | 75.0 / 8.0 | 78.0 / 10.0 | 60.0 / 6.0 | RFI-031 / DC-02 §6.7 |
| **Controlled Cycles of Conc. (COC)** | — | 4.00 (Max: 4.19) | 4.00 (Max: 4.17) | 4.00 (Max: 4.12) | WT-01 §4 / UFM 3-230-13 App. A |
| **Practical Scaling Index (PSI)** | — | 5.64 (Req: ≥ 5.60) | 5.63 (Req: ≥ 5.60) | 5.62 (Req: ≥ 5.60) | WT-01 §4 (Evaluated at CWR) |
| **Redundancy Capacity (N-1)** | tons | 902.5 (Req: ≥ 820.0) | 932.9 (Req: ≥ 880.0) | 1,202.6 (Req: ≥ 1,070.0) | PBS-P100 §5.1.3 / RFI-031 |
| **Redundancy Flow Ratio (WFRR)** | — | 1.0556 (Req: ≤ 1.25) | 1.0000 (Req: ≤ 1.25) | 1.1667 (Req: ≤ 1.25) | DC-02 §6.3 / YorkCalc Envelope |
| **Peak Coincident Demand** | kW | 513.25 | 566.90 | 628.72 | DC-02 §6.10 / E-601 Rev C |
| **MCC Spare Capacity** | kW | 528.00 (Margin 2.79%) | 590.00 (Margin 3.92%) | 641.14 (Margin 1.94%) | E-601 Rev C / RFI-034 Resp. 1 |
| **Annual Makeup Water** | kgal/yr | 9,293.5 | 12,307.1 | 16,813.2 | PW-LTR-014 / PW-LTR-019 |
| **Annual Water Allocation** | kgal/yr | 10,300.0 (Margin 9.77%) | 12,600.0 (Margin 2.32%) | 17,400.0 (Margin 3.37%) | PW-LTR-014 / PW-LTR-019 |
| **Peak Day Makeup Water** | gal/day | 55,860 (Alloc: 58,000) | 58,958 (Alloc: 62,000) | 73,086 (Alloc: 80,000) | PW-LTR-014 §2 |
| **Peak Day Sewer Blowdown** | gal/day | 13,924 (Limit: 14,500) | 14,705 (Limit: 15,800) | 18,234 (Limit: 20,800) | PW-LTR-014 §3 |
| **Basic Design LCC** | USD | $5,797,490.59 | $7,804,484.24 | $7,995,802.21 | EC-01 §5 / 10 CFR Part 436 |
| **Proposed Design LCC** | USD | $5,701,577.00 | $7,570,179.52 | $7,584,228.78 | 10 CFR Part 436 Subpart A |
| **Life-Cycle Net Savings (NS)** | USD | **$95,913.59** | **$234,304.71** | **$411,573.43** | EC-01 §1 (10 CFR 436.20) |

---

### 3. Project Record & Conflict Dispositions

#### Governing Documents vs. Superseded Materials
1. **Weather Criteria:** UFC 3-410-01 Change 1 (2025/2026) governs outdoor sizing conditions (1.0% annual WB + 5.0 °F open cooling tower adder = 80.0 °F). Cancelled UFC 3-400-02 (2018) was set aside.
2. **Water Treatment:** UFM 3-230-13 (2026) and WT-01 govern the water treatment programme, Puckorius Scaling Index, and allowable COC. Superseded UFC 3-230-13 (2023) was set aside.
3. **Drawings:** M-401 Revision C, S-401 Revision C, and E-501 Revision C govern equipment zones, intakes, structural loads, and electrical feeds. Superseded Revision B was set aside.
4. **Economics:** NIST IR 85-3273-40 (2025 release, 3.0% real DOE discount rate, Mountain Commercial Electricity factors) governs. Superseded 2024 edition (NIST IR 85-3273-39) was set aside.
5. **Electrical Spare Capacity:** Per RFI-034 Response 1, three new continuously running laboratory exhaust fans (EF-L7/8/9, totaling 18.86 kW electrical input) were added to the retained demand on MCC-R3, adjusting available spare capacity to 641.14 kW.
6. **Water Allocation:** Per PW-LTR-019 Amendment No. 1, the ANNEX annual allocation was amended to 12,600 kgal/yr.

#### Exact Governing Constraint and Conflict Declarations in `design_basis.md`

```
GOVERNING CONSTRAINT CUP: structural capacity (relative margin 0.0250)
GOVERNING CONSTRAINT ANNEX: water allocation (relative margin 0.0232)
GOVERNING CONSTRAINT LAB: structural capacity (relative margin 0.0162)

CONFLICT 1: ADOPTED UFC 3-410-01 2-4.2.4 | SET ASIDE GSA PBS-P100 5.3.1
CONFLICT 2: ADOPTED UFM 3-230-13 in full | SET ASIDE UFC 3-230-13 2023 edition
CONFLICT 3: ADOPTED M-401 Revision C | SET ASIDE M-401 Revision B
```

---

### 4. Deterministic Pre-Submission Verification Summary

1. **`verify_task_contract.py` / Physical Constraints:**
   - **Sound Power:** CTX-0600-S (94 dBA) and CTX-0900-H (93 dBA) comply with Section 23 65 00 §2.6 limit (≤ 102 dBA). CTX-1800-S (103 dBA) was excluded.
   - **Roof Layout & Setbacks:** All cell support frames lie strictly within equipment zones (M-401 Rev C) with required 6.0 ft air inlet clearances and > 26.0 ft separation from outdoor air intakes (P100 Table 5.2 requirement ≥ 25.0 ft).
   - **Roof Framing Superimposed Loads:** CTX-0600-S exerts 117.0 psf (allowable 120.0 psf on CUP-S2 and 124.0 psf on ANNEX-S2). CTX-0900-H on LAB sits entirely within Framing Zone LAB-S1 with an operating load of 124.0 psf (allowable 126.0 psf).
   - **Redundancy (Cooling Robustness Tier 1):** With the largest cell out of service at 81.0 °F WB, available chiller capacity is 902.5 tons on CUP (demanded 820), 932.9 tons on ANNEX (demanded 880), and 1,202.6 tons on LAB (demanded 1,070), all with CWS ≤ 90.7 °F (well below 95.0 °F machine limit) and WFRR ≤ 1.1667 (strictly within 1.25 correlation limit).
   - **Freeze Protection Determination:** The 99.6% annual dry-bulb temperature computed from the period of record is 41.0 °F > 32.0 °F; basin heaters and heat tracing are scheduled as `NO` per DC-02 §5.4.
2. **`audit_deliverable` Verification Gate:**
   - Deterministic audit of `output/submission.zip` passed all checks across all eight inner files.
   - DXFs: valid AC1024, correct layers (`M-CTWR-SCHD`, `M-CTWR-PLAN`, `G-TBLK`), closed polyline bounding boxes verified.
   - Workbooks: all five sheets populated with non-text numbers, 0 formula errors, 0 circular references, and 180 scenario bins covering 8,760.0 hours.
   - Cross-deliverable parity: complete numerical parity between DXF schedules, calculation workbooks, and the design basis.