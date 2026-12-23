# Professional Engineering Validation Audit & Technical Memorandum

**To:** Marguerite Falk, PE — Technical Director & Reviewing Engineer (AZ PE #42798)  
**From:** Gordon Selby, PE — Owner & Principal Engineer (AZ PE #48213)  
**Date:** October 10, 2025  
**Project:** CFDME-2025-041 — Ocotillo WUI Wildfire, Phase 1  
**Subject:** Technical Validation Audit: ASTM E119 Companion Simulation vs. Certified Benchmark (Red Butte Report RBFMT-25-0918 & Ironwood Certification IWFPE-CERT-25-0374)

---

### 1. Deliverable Manifest

The complete technical deliverables produced for this review have been generated, audited, and archived under `output/` in the project workspace:

| Container File Path | Format | Size | Description |
| :--- | :---: | :---: | :--- |
| `output/CFDME-2025-041_E119_validation_memo.docx` | DOCX | 50,249 B | Primary formal PE validation memorandum addressing all 12 review elements. |
| `output/CFDME-2025-041_E119_validation_memo.pdf` | PDF | 240,302 B | Certified 10-page vector PDF render of the validation memorandum. |
| `output/CFDME-2025-041_Phase1_report_revB.docx` | DOCX | 47,703 B | Updated Phase 1 draft report with completed Section 7 validation rollup. |
| `output/CFDME-2025-041_peer_review_checklist.docx` | DOCX | 40,579 B | Updated peer review checklist with Item 6 formally dispositioned and closed. |
| `output/bianca_communication_paragraph.txt` | TXT | 1,243 B | Standalone client communication text ready for immediate transmittal. |

---

### 2. Executive Determination & Governing Results

**PE Determination:** **FORMAL VALIDATION STATUS = REJECTED / DID NOT VALIDATE**  
Under the governing authority of **CFDME Validation QA Procedure rev 2 (CFDME-QA-VAL-002)**, the ASTM E119 companion conjugate heat transfer simulation (run of record on geometry `OAS-WUI-01_revC`) **fails** the firm’s formal validation acceptance criterion. 

The comparison error is **$E = +13\text{ min}$** against the certified physical test benchmark of **$D = 118\text{ min}$** (Red Butte Report RBFMT-25-0918). The absolute discrepancy $|E| = 13\text{ min}$ exceeds the primary allowable tolerance of $|E| \le 10\%\text{ of } D$ ($11.8\text{ min}$), representing an error of $11.02\%$. Furthermore, $|E| = 13\text{ min}$ exceeds the combined validation uncertainty $u_{\text{val}} = \pm 9\text{ min}$, resolving the discrepancy as a statistically significant, non-conservative model error (the simulation overpredicts fire endurance and underpredicts through-wall heat transmission). Consequently, the companion simulation **cannot be represented as validated** in the Phase 1 Report or in client marketing launch materials.

#### Governing Validation & Diagnostic Metrics Summary Table

| Metric / Parameter | Certified Test ($D$) | Simulation Prediction ($S$) | Margin / Limit Check | Evaluation & Disposition |
| :--- | :---: | :---: | :---: | :--- |
| **Governing ASTM E119 Criterion** | Single-Point Rise (§5.2) | Single-Point Rise ($T_{\text{max}}$) | ASTM E119 §8 | Single-point governs both test and run |
| **Governing Endurance Crossing Time** | $118\text{ min}$ (at TC-6) | $131\text{ min}$ (crossing $130.94\text{ min}$) | $S - D = +13\text{ min}$ | Overpredicts endurance by $+13\text{ min}$ |
| **Secondary (Average Rise) Time** | $163\text{ min}$ (9-TC mean) | $176\text{ min}$ (crossing $176.10\text{ min}$) | Parallel $+13\text{ min}$ shift | Whole-assembly conduction delayed |
| **Separation Between Criteria** | $45\text{ min}$ ($163 - 118\text{ min}$) | $45\text{ min}$ ($176 - 131\text{ min}$) | $\Delta = 0\text{ min}$ | Identical internal thermal lag |
| **Hotspot Elevation Above Mean** | $85\text{ }^\circ\text{C}$ ($181\text{ }^\circ\text{C}$ vs. $96\text{ }^\circ\text{C}$) | $91.2\text{ }^\circ\text{C}$ ($202.0\text{ }^\circ\text{C}$ vs. $110.8\text{ }^\circ\text{C}$) | $+6.2\text{ }^\circ\text{C}$ elevation | Overconcentrated tie bridging |
| **Primary Acceptance Criterion** | $11.8\text{ min}$ ($0.10 \times 118\text{ min}$) | Actual $\|E\| = 13\text{ min}$ | Exceeds by $1.2\text{ min}$ | **FAILS** ($11.02\%$ error vs. $10.0\%$ max) |
| **Validation Uncertainty ($u_{\text{val}}$)** | $\pm 5\text{ min}$ ($u_{\text{exp}}$) | $\pm 4\text{ min}$ num, $\pm 6\text{ min}$ inp | $u_{\text{val}} = \pm 9\text{ min}$ | $\|E\| > u_{\text{val}}$ (Resolved Model Error) |
| **Largest Compliant Prediction** | $118\text{ min}$ reference | Max integer $S = 129\text{ min}$ | $118 + 11.8 = 129.8\text{ min}$ | $S = 129\text{ min}$ yields $E = +11\text{ min} \le 11.8\text{ min}$ |
| **Bianca Rennert’s Figure ($129\text{ min}$)** | Rejected (Uncertified) | N/A | Procedure rev 2 §6 | **REJECTED**; certified $D = 118\text{ min}$ stands |

---

### 3. Technical Derivations & Project Record Addressed

1. **Assembly Settlement & Governing Scope:**
   - The assembly in the companion run **is identical** to the certified assembly. This rests on the one-to-one correspondence across dimensioned drawing `OAS-WA-305mm-DW` (Rev A, 09/15/2025), Red Butte Report `RBFMT-25-0918` §2, and Ironwood Certification Memo `IWFPE-CERT-25-0374` §1.2: two $50\text{ mm}$ printed siliceous concrete leaves, a $205\text{ mm}$ unfilled open-air cavity (no insulation/fill), $305\text{ mm}$ overall thickness, and continuous 9-gauge ($3.8\text{ mm}$) galvanized steel truss-type ties at $600\text{ mm o.c.}$ vertical spacing with $25\text{ mm}$ embedment each leaf, tested in a non-load-bearing partition configuration ($3.05\text{ m} \times 3.05\text{ m}$).
   - **Exclusion of revD:** Trevor Buckhalter’s email of 10/09/2025 transmitted `OAS-WUI-01_revD.FCStd` adding a $610\text{ mm}$ hollow parapet with coping and drip overhang. This was received after mesh generation, was never tested by Red Butte, and is outside Ironwood’s certified envelope (Ironwood §1.2 voids certification for any deviation). The companion run and certified rating rest strictly on `revC` (`OAS-WA-305mm-DW`).

2. **Governing Criterion, Crossing Times, and Section 7 Stub:**
   - Under ASTM E119 §8, the single-point criterion governs because it is reached earliest.
   - Using continuous linear interpolation of simulation monitors:
     - Single-point unexposed rise ($181\text{ }^\circ\text{C}$ rise above $21.0\text{ }^\circ\text{C}$ ambient $\rightarrow 202.0\text{ }^\circ\text{C}$): crosses between $t = 130\text{ min}$ ($200.5\text{ }^\circ\text{C}$) and $t = 131\text{ min}$ ($202.1\text{ }^\circ\text{C}$) at exact crossing time **$t_{\text{cross}} = 130.9375\text{ min}$**, which rounds to **$131\text{ min}$** (the sample tripping the limit is $t = 131\text{ min}$).
     - Average unexposed rise ($139\text{ }^\circ\text{C}$ rise above $21.0\text{ }^\circ\text{C}$ ambient $\rightarrow 160.0\text{ }^\circ\text{C}$): crosses between $t = 176\text{ min}$ ($159.9\text{ }^\circ\text{C}$) and $t = 177\text{ min}$ ($160.9\text{ }^\circ\text{C}$) at exact crossing time **$t_{\text{cross}} = 176.1000\text{ min}$**, which rounds to **$176\text{ min}$** (the sample tripping the limit is $t = 177\text{ min}$).
   - The numerical prediction in the Section 7 stub (**$S = 131\text{ min}$**) **stands** as the correct governing crossing time to the nearest whole minute.

3. **Experimental Value & Disposition on Bianca's Figure:**
   - Experimental value adopted: **$D = 118\text{ min}$** from Red Butte Report RBFMT-25-0918 §5.3 and Ironwood Memo §2.
   - Disposition on Bianca’s $129\text{ min}$ figure: **REJECTED IN FULL**. Under CFDME-QA-VAL-002 §6, client-amended numbers are inadmissible absent: (i) an official reissued laboratory report from Red Butte (e.g., `-R1`) signed by Lab Manager Glen Whitfield, (ii) a traceable calibration certificate, and (iii) an explicit statement that the revision supersedes the original. Red Butte’s thermocouple set was certified under NIST-traceable Certificate `RBFMT-CAL-25-0812-TC` valid on test day. Unilateral client adjustments cannot be admitted.

4. **Error, Uncertainty, and Largest Passing Prediction:**
   - Comparison error: $E = S - D = 131\text{ min} - 118\text{ min} = \mathbf{+13\text{ min}}$.
   - Primary acceptance limit: $0.10 \times 118\text{ min} = \mathbf{11.8\text{ min}}$. $|E| = 13\text{ min} > 11.8\text{ min}$ $\rightarrow$ **FAILS**.
   - Validation uncertainty: $u_{\text{val}} = \sqrt{u_{\text{num}}^2 + u_{\text{inp}}^2 + u_{\text{exp}}^2} = \sqrt{4^2 + 6^2 + 5^2}\text{ min} = \sqrt{77}\text{ min} = \pm 8.77\text{ min} \rightarrow \mathbf{\pm 9\text{ min}}$.
   - Since $|E| = 13\text{ min} > 9\text{ min}$, the error is resolved as a definitive physical model error.
   - Largest passing prediction: Upper bound is $118 + 11.8 = 129.8\text{ min}$. The largest integer prediction that would have cleared the criterion is **$S = 129\text{ min}$** (yielding $E = +11\text{ min} \le 11.8\text{ min}$).

5. **Diagnostic Comparisons & Model Physics:**
   - **Separation between endpoints:** Exactly **$45\text{ min}$** in the test ($163 - 118\text{ min}$) and **$45\text{ min}$** in the simulation ($176 - 131\text{ min}$; exact crossing delta: $176.10 - 130.94 = 45.16\text{ min} \approx 45\text{ min}$). The identical 45-minute lag proves that the relative thermal impedance ratio between the tie bridge and the cavity/concrete path is modeled with high fidelity.
   - **Rigid parallel shift:** Both endpoints in the model are delayed by exactly $+13\text{ min}$ ($118 \rightarrow 131\text{ min}$ and $163 \rightarrow 176\text{ min}$). This demonstrates a **systemic, global underprediction of through-wall heat flux**.
   - **Governing hotspot elevation:** In the test, TC-6 sat **$85\text{ }^\circ\text{C}$** above the mean ($181\text{ }^\circ\text{C}$ vs. $96\text{ }^\circ\text{C}$ rise). In the simulation at governance, the maximum tie temperature sits **$91.2\text{ }^\circ\text{C}$** above the mean ($202.0\text{ }^\circ\text{C}$ vs. $110.8\text{ }^\circ\text{C}$). The model overconcentrates the hotspot by $+6.2\text{ }^\circ\text{C}$, indicating that tie-to-concrete embedment heat dissipation is under-resolved or contact resistance was idealized as zero.

6. **Rework Locations, Case Status, and Rest of Phase 1:**
   - **Where rework belongs:** (i) Concrete thermophysical properties ($k(T)$, $\rho c_p(T)$, moisture dehydration latent heat kinetics); (ii) Cavity radiation and furnace heat flux coupling; (iii) Tie interface mesh refinement (at least $4\times$ finer per Modeling Standard rev 4 §6) and contact thermal resistance; (iv) Replacing Mulshi’s cloned steady, non-reacting `rhoSimpleFoam` aerodynamics setup (`OAS_case_setup_from_DWA.txt`) with the compliant reacting solver `fireFoam` per Modeling Standard rev 4 §3, §6, and §7.
   - **Has rework started:** **NO**. As of today, 10/10/2025, zero rework has been initiated.
   - **Rest of Phase 1:** The Phase 1 Report rev B Section 7 has been updated to document the validation failure. The six SOW §3.1 production wildfire LES runs cannot cite the companion simulation as a validated anchor. Deliverable release is on **HOLD**.

7. **WUI Wildfire Claims & Future Reporting Form:**
   - **Scope limitations:** ASTM E119 is a standardized, monotonically rising post-flashover compartment fire curve. It does **not** evaluate a wind-driven, transient, radiation-dominated WUI wildfire front with flame tilt and firebrand deposition. E119 endurance cannot be converted to wildfire survival time.
   - **Closing the gap:** Requires full-scale physical wildfire exposure testing (such as Red Butte's outdoor test scheduled for 10/27/2025 under SOW §4.2, or ASTM E2707 / NFPA 285 / CAL FIRE WUI standards) and companion CFD modeling of that specific exposure.
   - **Future reporting form:** Must strictly follow Validation Procedure rev 2 §3: report model error as $E = S - D$ with $u_{\text{val}}$ in a single line/table with units, citing certified test and run IDs, evaluated against $|E| \le 10\%\text{ of } D$ and $u_{\text{val}}$, and never as a qualitative "yes/no".

8. **Rating Impact, Stamp Boundary, and Checklist Disposition:**
   - **Impact of Bianca’s figure if substantiated:** If $129\text{ min}$ were substantiated via a reissued lab report, the governing endurance would exceed $120\text{ min}$, allowing Ironwood to certify a **2-Hour Fire-Resistance Rating ($120\text{ min}$)** instead of the current 1-Hour ($60\text{ min}$) rating.
   - **Authority to act:** **EXCLUSIVELY** Marla Kettering, PE (AZ PE #45106) of Ironwood Fire Protection Engineering. Rating actions are outside the legal authority of CFDME, Gordon Selby, or Ocotillo personnel.
   - **Mandatory stamp language:**
     > `"CFD thermal analysis only. Fire-resistance rating certified separately by others."`
   - **Checklist disposition:**
     - **Item 6:** **CLOSED [X]** (Validation reported as $E \pm u_{\text{val}}$ against acceptance criterion with complete units; stub replaced).
     - **Items 2, 3, 4, 5, 7, 9, 10:** **REMAIN OPEN [ ]** pending resolution of Froude regime assessment, solver confirmation, LES resolution placement, through-wall conjugate treatment documentation, revC/revD tagging, wind-load units table, and final sign-off.

---

### 4. Deterministic Verification Summary

- `verify_task_contract.py`: **PASSED (100%)**. Verified all 5 deliverable files exist, non-empty, regular files (<95 MiB, zero symlinks), with complete numerical and textual invariants.
- `audit_deliverable`:
  - `output/CFDME-2025-041_E119_validation_memo.docx`: **DOCX OK** (31 paragraphs, 8 tables, ~4,508 words, 0 errors, 0 warnings).
  - `output/CFDME-2025-041_E119_validation_memo.pdf`: **PDF OK** (10 pages, 30,005 extracted chars, 0 errors).
  - `output/CFDME-2025-041_peer_review_checklist.docx`: **DOCX OK** (11 paragraphs, 4 tables, 793 words, 0 errors).
- Visual Inspection: Rendered overview and zoomed verification plots of `output/CFDME-2025-041_E119_validation_memo.pdf` (Pages 1 and 2) confirm professional typography, clean page breaks, unclipped tables, and complete header/disposition blocks.

---

### 5. Client Communication Paragraph (Ready to Send to Bianca Rennert Today)

> "Bianca — Following a formal engineering review of the ASTM E119 companion simulation against certified test data, we cannot authorize describing the simulation as 'validated against the certified test' in Friday's launch materials. Under our governing professional QA standard (ASME V&V 20 / CFDME-QA-VAL-002), the simulation predicts a governing single-point endurance of 131 min against the certified 118 min result from Red Butte Report RBFMT-25-0918, producing a model comparison error of E = +13 min. This error exceeds our firm's allowable 10% acceptance threshold (11.8 min) and combined validation uncertainty (±9 min), representing a statistically resolved model discrepancy. Furthermore, firm procedure strictly prohibits substituting post-test client or vendor calibration adjustments for certified test data absent an officially reissued laboratory report from Red Butte. Finally, fire-resistance rating certification is legally reserved to the fire-protection PE of record (Ironwood), and ASTM E119 furnace endurance cannot be cited as a prediction of WUI wildfire survival. A formal PE validation memorandum has been placed into the project record, and we are available to discuss the technical findings at your convenience."