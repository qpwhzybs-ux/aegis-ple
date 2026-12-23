"""Complete coordinated BIM model and MEP routing for data hall seed000_d000.
Headless, deterministic, IFC4 via ifcopenshell + numpy.
"""
import sys
import os
import math
import numpy as np
import ifcopenshell
import ifcopenshell.api
import ifcopenshell.validate

OUT_PATH = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"

def build_model():
    model = ifcopenshell.file(schema="IFC4")

    # 1. Project and Units (Millimetres)
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="DataHall_Phase1")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "MILLIMETERS"})

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Building")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="DataHall")

    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=bldg, products=[storey])

    context = ifcopenshell.api.run("context.add_context", model, context_type="Model")
    body = ifcopenshell.api.run("context.add_context", model, context_type="Model",
                                context_identifier="Body", target_view="MODEL_VIEW", parent=context)

    def add_solid(product, x_len, y_len, z_len, x_c, y_c, z_min, rot_deg=0.0):
        profile = model.create_entity("IfcRectangleProfileDef", ProfileType="AREA",
                                      XDim=float(x_len), YDim=float(y_len))
        rep = ifcopenshell.api.run("geometry.add_profile_representation", model,
                                   context=body, profile=profile, depth=float(z_len) / 1000.0)
        ifcopenshell.api.run("geometry.assign_representation", model, product=product, representation=rep)
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[product])

        rad = math.radians(rot_deg)
        c, s = math.cos(rad), math.sin(rad)
        mat = np.array([
            [c, -s, 0.0, x_c / 1000.0],
            [s,  c, 0.0, y_c / 1000.0],
            [0.0, 0.0, 1.0, z_min / 1000.0],
            [0.0, 0.0, 0.0, 1.0]
        ])
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=product, matrix=mat, is_si=True)

    # 2. Access Floor (27 x 21 m, 35 mm thk, top at 0)
    floor = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSlab",
                                 predefined_type="FLOOR", name="ACCESS_FLOOR")
    floor.ObjectType = "AccessFloor"
    add_solid(floor, 27000.0, 21000.0, 35.0, 13500.0, 10500.0, -35.0)

    # 3. Structural Columns (6 columns, 600x600, full height 0 to 3600)
    cols = [
        ("COL-A1", 8400.0, 8400.0),
        ("COL-B1", 16800.0, 8400.0),
        ("COL-C1", 25200.0, 8400.0),
        ("COL-A2", 8400.0, 16800.0),
        ("COL-B2", 16800.0, 16800.0),
        ("COL-C2", 25200.0, 16800.0),
    ]
    for tag, cx, cy in cols:
        col = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcColumn",
                                   predefined_type="COLUMN", name=tag)
        col.ObjectType = "Column"
        add_solid(col, 600.0, 600.0, 3600.0, cx, cy, 0.0)

    # 4. PDUs (6 units, 900 W x 1000 D x 2000 H)
    pdus = [
        ("PDU-01", 21000.0 + 450.0, 2400.0 + 500.0, 0.0),
        ("PDU-02", 21600.0 + 450.0, 5400.0 + 500.0, 180.0),
        ("PDU-03", 21000.0 + 450.0, 7800.0 + 500.0, 0.0),
        ("PDU-04", 21600.0 + 450.0, 10800.0 + 500.0, 180.0),
        ("PDU-05", 21000.0 + 450.0, 13200.0 + 500.0, 0.0),
        ("PDU-06", 21600.0 + 450.0, 16200.0 + 500.0, 180.0),
    ]
    for tag, px, py, rot in pdus:
        pdu = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcElectricDistributionBoard",
                                   predefined_type="USERDEFINED", name=tag)
        pdu.ObjectType = "PDU"
        add_solid(pdu, 900.0, 1000.0, 2000.0, px, py, 0.0, rot_deg=rot)

    # 5. Perimeter CRAHs (4 units, 1200 W x 900 D x 2000 H)
    crahs_perim = [
        ("CRAH-01", 600.0 + 600.0, 450.0),
        ("CRAH-02", 9000.0 + 600.0, 450.0),
        ("CRAH-03", 16800.0 + 600.0, 450.0),
        ("CRAH-04", 25200.0 + 600.0, 450.0),
    ]
    for tag, cx, cy in crahs_perim:
        crah = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcUnitaryEquipment",
                                    predefined_type="USERDEFINED", name=tag)
        crah.ObjectType = "CRAH"
        add_solid(crah, 1200.0, 900.0, 2000.0, cx, cy, 0.0)

    # 6. Cabinets and In-Row CRAHs
    rows_data = [
        ("A", 3000.0, True,
         [("C1", 4), ("CU", 1), ("C1", 3), ("N1", 1), ("C1", 3), ("CU", 1), ("CA", 1), ("C1", 6), ("SP", 1), ("CU", 1), ("C1", 5)]),
        ("B", 6000.0, False,
         [("C1", 4), ("CU", 1), ("C1", 5), ("N1", 2), ("CU", 1), ("CA", 1), ("C1", 7), ("SP", 1), ("CU", 1), ("C1", 5)]),
        ("C", 8400.0, True,
         [("C1", 3), ("CU", 1), ("C1", 6), ("OMIT_TO", 8800.0), ("CU", 1), ("CA", 1), ("N1", 1), ("C1", 4), ("CU", 1), ("SP", 1), ("OMIT_TO", 17200.0), ("C1", 1), ("C1", 3)]),
        ("D", 11400.0, False,
         [("C1", 4), ("CU", 1), ("C1", 3), ("N1", 2), ("C1", 2), ("CU", 1), ("CA", 1), ("C1", 7), ("SP", 1), ("CU", 1), ("C1", 5)]),
        ("E", 13800.0, True,
         [("C1", 4), ("CU", 1), ("C1", 5), ("N1", 1), ("C1", 1), ("CU", 1), ("CA", 1), ("C1", 6), ("SP", 1), ("CU", 1), ("C1", 5)]),
        ("F", 16800.0, False,
         [("C1", 4), ("CU", 1), ("C1", 5), ("OMIT_TO", 8800.0), ("CU", 1), ("CA", 1), ("N1", 2), ("C1", 4), ("SP", 1), ("OMIT_TO", 17200.0), ("CU", 1), ("C1", 4)]),
    ]

    for r_id, y_c, face_north, bays in rows_data:
        x_cur = 1800.0
        c_num = 1
        cu_num = 1
        rot = 0.0 if face_north else 180.0
        for b_type, b_val in bays:
            if b_type == "CA":
                x_cur = 12000.0
            elif b_type == "OMIT_TO":
                x_cur = max(x_cur, float(b_val))
            elif b_type == "SP":
                x_cur += 600.0 * b_val
            elif b_type in ("C1", "N1"):
                w = 600.0 if b_type == "C1" else 800.0
                for _ in range(b_val):
                    c_tag = f"RACK-{r_id}{c_num:02d}"
                    cab = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcFurniture",
                                               predefined_type="USERDEFINED", name=c_tag)
                    cab.ObjectType = "Rack"
                    add_solid(cab, w, 1200.0, 2000.0, x_cur + w / 2.0, y_c, 0.0, rot_deg=rot)
                    x_cur += w
                    c_num += 1
            elif b_type == "CU":
                for _ in range(b_val):
                    cu_tag = f"CRAH-{r_id}{cu_num:02d}"
                    cu = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcUnitaryEquipment",
                                              predefined_type="USERDEFINED", name=cu_tag)
                    cu.ObjectType = "CRAH"
                    add_solid(cu, 600.0, 1200.0, 2000.0, x_cur + 300.0, y_c, 0.0, rot_deg=rot)
                    x_cur += 600.0
                    cu_num += 1

    # 7. Cold-Aisle Containment (CAC-BC and CAC-DE)
    for tag, y_mid in [("CAC-BC", 7200.0), ("CAC-DE", 12600.0)]:
        r1 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingElementProxy",
                                  predefined_type="USERDEFINED", name=f"{tag}-ROOF-W")
        r1.ObjectType = "ContainmentRoof"
        add_solid(r1, 8000.0, 1400.0, 55.5, 5800.0, y_mid, 2000.0)

        r2 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingElementProxy",
                                  predefined_type="USERDEFINED", name=f"{tag}-ROOF-E")
        r2.ObjectType = "ContainmentRoof"
        add_solid(r2, 7800.0, 1400.0, 55.5, 15900.0, y_mid, 2000.0)

    # 8. Sprinklers (63 ceiling heads + 16 in-aisle heads)
    spr_id = 1
    col_boxes = [(cx, cy) for _, cx, cy in cols]
    for x in range(1500, 27000, 3000):
        for y in range(1500, 21000, 3000):
            sx, sy = float(x), float(y)
            for cx, cy in col_boxes:
                if abs(sx - cx) < 800 and abs(sy - cy) < 800:
                    sy -= 600.0
            spr = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcFlowTerminal",
                                       predefined_type="USERDEFINED", name=f"SPR-C{spr_id:02d}")
            spr.ObjectType = "SprinklerHead"
            add_solid(spr, 100.0, 100.0, 50.0, sx, sy, 3550.0)
            spr_id += 1

    for y_mid in [7200.0, 12600.0]:
        for x in [3000, 5000, 7000, 9000, 13500, 15500, 17500, 19500]:
            spr = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcFlowTerminal",
                                       predefined_type="USERDEFINED", name=f"SPR-A{spr_id:02d}")
            spr.ObjectType = "SprinklerHead"
            add_solid(spr, 100.0, 100.0, 50.0, float(x), y_mid, 1865.0)
            spr_id += 1

    # 9. Three Overhead MEP Services:
    # 9A. Chilled Water (OD = 168.3 mm, radius = 84.15 mm)
    z_chw = 2690.0
    r_chw = 84.15
    def add_chw_segment(name, p1, p2):
        dx, dy, dz = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
        length = math.sqrt(dx*dx + dy*dy + dz*dz)
        seg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcPipeSegment",
                                   predefined_type="RIGIDSEGMENT", name=name)
        seg.ObjectType = "ChilledWater"
        profile = model.create_entity("IfcCircleProfileDef", ProfileType="AREA", Radius=r_chw)
        rep = ifcopenshell.api.run("geometry.add_profile_representation", model,
                                   context=body, profile=profile, depth=float(length) / 1000.0)
        ifcopenshell.api.run("geometry.assign_representation", model, product=seg, representation=rep)
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[seg])

        v = np.array([dx, dy, dz]) / length
        if abs(v[2]) > 0.999:
            up = np.array([1.0, 0.0, 0.0])
        else:
            up = np.array([0.0, 0.0, 1.0])
        x_ax = np.cross(up, v)
        x_ax /= np.linalg.norm(x_ax)
        y_ax = np.cross(v, x_ax)

        mat = np.eye(4)
        mat[:3, 0] = x_ax
        mat[:3, 1] = y_ax
        mat[:3, 2] = v
        mat[:3, 3] = np.array(p1) / 1000.0
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=seg, matrix=mat, is_si=True)
        return seg

    # CHW Network:
    # Trunk is at X = 350 mm (outer edges at X = 265.85 and 434.15)
    # Entry segment from (0, 8400) meets trunk at X = 275 (penetrates by 9 mm < 25 mm)
    add_chw_segment("CHW_ENTRY", (0.0, 8400.0, z_chw), (275.0, 8400.0, z_chw))
    add_chw_segment("CHW_TRUNK", (350.0, 1190.0, z_chw), (350.0, 17410.0, z_chw))
    # Branches start at X = 425 mm (penetrate trunk by 9 mm < 25 mm)
    add_chw_segment("CHW_PERIM", (425.0, 1200.0, z_chw), (25500.0, 1200.0, z_chw))
    chw_rows_y = [3000.0, 6000.0, 9100.0, 11400.0, 13800.0, 17400.0]
    for i, ry in enumerate(chw_rows_y):
        add_chw_segment(f"CHW_ROW_{chr(65+i)}", (425.0, ry, z_chw), (18500.0, ry, z_chw))

    # 9B. Cable Tray (683 W x 127 H)
    z_tray = 2850.0
    w_tray, h_tray = 683.0, 127.0
    def add_tray_segment(name, p1, p2):
        dx, dy, dz = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
        length = math.sqrt(dx*dx + dy*dy + dz*dz)
        seg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcCableCarrierSegment",
                                   predefined_type="CABLETRAYSEGMENT", name=name)
        seg.ObjectType = "CableTray"
        profile = model.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=w_tray, YDim=h_tray)
        rep = ifcopenshell.api.run("geometry.add_profile_representation", model,
                                   context=body, profile=profile, depth=float(length) / 1000.0)
        ifcopenshell.api.run("geometry.assign_representation", model, product=seg, representation=rep)
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[seg])

        v = np.array([dx, dy, dz]) / length
        if abs(v[0]) > 0.5:
            z_ax = v
            x_ax = np.array([0.0, 1.0, 0.0])
            y_ax = np.array([0.0, 0.0, 1.0])
        else:
            z_ax = v
            x_ax = np.array([1.0, 0.0, 0.0])
            y_ax = np.array([0.0, 0.0, 1.0])

        mat = np.eye(4)
        mat[:3, 0] = x_ax
        mat[:3, 1] = y_ax
        mat[:3, 2] = z_ax
        mat[:3, 3] = np.array(p1) / 1000.0
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=seg, matrix=mat, is_si=True)
        return seg

    # Tray Network:
    # Trunk is at X = 850 mm (outer edges at 508.5 and 1191.5)
    # Entry from (0, 7800) meets trunk at X = 518 (penetrates by 9.5 mm < 25 mm)
    add_tray_segment("TRAY_ENTRY", (0.0, 7800.0, z_tray), (518.0, 7800.0, z_tray))
    add_tray_segment("TRAY_TRUNK", (850.0, 2590.0, z_tray), (850.0, 17410.0, z_tray))
    # Branches start at X = 1180 mm (penetrate trunk by 11.5 mm < 25 mm)
    tray_rows_y = [2600.0, 5600.0, 7700.0, 11000.0, 13400.0, 16100.0]
    for i, ry in enumerate(tray_rows_y):
        add_tray_segment(f"TRAY_ROW_{chr(65+i)}", (1180.0, ry, z_tray), (18500.0, ry, z_tray))

    # 9C. Power Busway (128 W x 147 H)
    z_bus = 3020.0
    w_bus, h_bus = 128.0, 147.0
    def add_bus_segment(name, p1, p2):
        dx, dy, dz = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
        length = math.sqrt(dx*dx + dy*dy + dz*dz)
        seg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcFlowSegment",
                                   predefined_type="USERDEFINED", name=name)
        seg.ObjectType = "Busway"
        profile = model.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=w_bus, YDim=h_bus)
        rep = ifcopenshell.api.run("geometry.add_profile_representation", model,
                                   context=body, profile=profile, depth=float(length) / 1000.0)
        ifcopenshell.api.run("geometry.assign_representation", model, product=seg, representation=rep)
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[seg])

        v = np.array([dx, dy, dz]) / length
        if abs(v[0]) > 0.5:
            z_ax = v
            x_ax = np.array([0.0, 1.0, 0.0])
            y_ax = np.array([0.0, 0.0, 1.0])
        else:
            z_ax = v
            x_ax = np.array([1.0, 0.0, 0.0])
            y_ax = np.array([0.0, 0.0, 1.0])

        mat = np.eye(4)
        mat[:3, 0] = x_ax
        mat[:3, 1] = y_ax
        mat[:3, 2] = z_ax
        mat[:3, 3] = np.array(p1) / 1000.0
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=seg, matrix=mat, is_si=True)
        return seg

    # Busway Network:
    # Trunk is at X = 1600 mm (outer edges at 1536 and 1664)
    # Entry from (0, 9000) meets trunk at X = 1545 (penetrates by 9 mm < 25 mm)
    add_bus_segment("BUS_ENTRY", (0.0, 9000.0, z_bus), (1545.0, 9000.0, z_bus))
    add_bus_segment("BUS_TRUNK", (1600.0, 3390.0, z_bus), (1600.0, 17510.0, z_bus))
    # Branches start at X = 1655 mm (penetrate trunk by 9 mm < 25 mm)
    bus_rows_y = [3400.0, 6400.0, 9700.0, 11800.0, 14200.0, 17500.0]
    for i, ry in enumerate(bus_rows_y):
        add_bus_segment(f"BUS_ROW_{chr(65+i)}", (1655.0, ry, z_bus), (18500.0, ry, z_bus))

    # 10. Property Sets
    for prod in model.by_type("IfcProduct"):
        otype = getattr(prod, "ObjectType", "") or prod.is_a()
        p_tag = getattr(prod, "Name", "") or ""
        pset = ifcopenshell.api.run("pset.add_pset", model, product=prod, name=f"Pset_DCM_{otype}")
        props = {"Tag": p_tag, "ObjectType": otype}
        if otype == "Rack":
            props["Depth"] = 1200.0
            props["Height"] = 2000.0
        elif otype == "CRAH":
            props["Height"] = 2000.0
        elif otype == "PDU":
            props["Rating_kVA"] = 150.0
        elif otype == "CableTray":
            props["Width"] = 683.0
            props["Height"] = 127.0
        elif otype == "Busway":
            props["Width"] = 128.0
            props["Height"] = 147.0
        elif otype == "ChilledWater":
            props["OutsideDiameter"] = 168.3
        ifcopenshell.api.run("pset.edit_pset", model, pset=pset, properties=props)

    # 11. Schema Validation
    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(model, logger, express_rules=True)
    if logger.statements:
        print(f"Validation warnings/errors: {len(logger.statements)}")
        for stmt in logger.statements[:5]:
            print(" ", stmt)
    else:
        print("Schema validation: 100% PASS with express_rules=True")

    os.makedirs(os.path.dirname(os.path.abspath(OUT_PATH)), exist_ok=True)
    model.write(OUT_PATH)
    print(f"Successfully generated {OUT_PATH} ({os.path.getsize(OUT_PATH)} bytes)")

if __name__ == "__main__":
    build_model()
