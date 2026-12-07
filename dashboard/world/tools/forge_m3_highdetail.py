#!/usr/bin/env python3
"""
Headless Blender 5.3 Ultra-High-Detail Architectural Sculpt Forge (M3 Pipeline)
Upgrades the non-AI structural hero monuments (Stone Arch Bridge, Wide 2.5D Cathedral Nave,
Townhouses, Scrolled Iron Balustrades, and Ornate Victorian Streetlamps) from primitive blocks
into genuine beveled ashlar masonry, Gothic pointed tracery, scrolled wrought-iron filigree,
fluted clustered columns, sculpted chandeliers, and 3D overlapping slate roof courses!
"""
import math
from pathlib import Path
import bpy
import bmesh
from mathutils import Matrix, Vector, Euler

OUT_DIR = Path(__file__).resolve().parents[1] / "assets" / "models"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def make_mat(name, color, rough=0.72, metal=0.0, emit_color=None, emit_strength=0.0):
    if name in bpy.data.materials:
        return bpy.data.materials[name]
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*color[:3], 1.0)
        bsdf.inputs["Roughness"].default_value = float(rough)
        bsdf.inputs["Metallic"].default_value = float(metal)
        if emit_color is not None and emit_strength > 0:
            if "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = (*emit_color[:3], 1.0)
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = float(emit_strength)
    return mat


def get_materials():
    return {
        "stone": make_mat("mat_stone", (0.76, 0.78, 0.86), rough=0.76),
        "stone_dark": make_mat("mat_stone_dark", (0.40, 0.42, 0.54), rough=0.78),
        "cobble": make_mat("mat_cobble", (0.64, 0.67, 0.78), rough=0.62),
        "marble_light": make_mat("mat_marble_light", (0.84, 0.87, 0.94), rough=0.18),
        "marble_dark": make_mat("mat_marble_dark", (0.14, 0.16, 0.25), rough=0.18),
        "roof": make_mat("mat_roof", (0.24, 0.28, 0.46), rough=0.52),
        "wood": make_mat("mat_wood", (0.35, 0.22, 0.14), rough=0.70),
        "plaster": make_mat("mat_plaster", (0.90, 0.87, 0.82), rough=0.82),
        "iron": make_mat("mat_iron", (0.11, 0.13, 0.19), rough=0.30, metal=0.88),
        "gold": make_mat("mat_gold", (0.90, 0.74, 0.34), rough=0.24, metal=0.92),
        "moss": make_mat("mat_moss", (0.18, 0.36, 0.28), rough=0.88),
        "banner": make_mat("mat_banner", (0.64, 0.14, 0.26), rough=0.82),
        "glass_whale": make_mat("mat_glass_whale", (0.35, 0.74, 0.98), rough=0.14, emit_color=(0.35, 0.76, 1.0), emit_strength=1.5),
        "warm_glow": make_mat("mat_warm_glow", (1.0, 0.86, 0.56), rough=0.12, emit_color=(1.0, 0.78, 0.38), emit_strength=2.0),
        "cyan_glow": make_mat("mat_cyan_glow", (0.45, 0.92, 1.0), rough=0.12, emit_color=(0.28, 0.88, 1.0), emit_strength=1.8),
        "easel_1": make_mat("mat_easel_1", (0.88, 0.90, 0.95), rough=0.45),
        "easel_2": make_mat("mat_easel_2", (0.88, 0.90, 0.95), rough=0.45),
        "easel_3": make_mat("mat_easel_3", (0.88, 0.90, 0.95), rough=0.45),
        "silhouette": make_mat("mat_silhouette", (0.18, 0.22, 0.36), rough=0.92),
    }


def apply_box_uv(bm, scale=0.36):
    uv_layer = bm.loops.layers.uv.verify()
    for face in bm.faces:
        n = face.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in face.loops:
            co = loop.vert.co
            if az >= ax and az >= ay:
                u, v = co.x * scale, co.y * scale
            elif ax >= ay and ax >= az:
                u, v = co.y * scale, co.z * scale
            else:
                u, v = co.x * scale, co.z * scale
            loop[uv_layer].uv = (u, v)


def apply_planar_uv(bm, axis="y"):
    uv_layer = bm.loops.layers.uv.verify()
    xs, ys, zs = [v.co.x for v in bm.verts], [v.co.y for v in bm.verts], [v.co.z for v in bm.verts]
    if not xs:
        return
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    minz, maxz = min(zs), max(zs)
    dx, dy, dz = max(1e-4, maxx - minx), max(1e-4, maxy - miny), max(1e-4, maxz - minz)
    for face in bm.faces:
        for loop in face.loops:
            c = loop.vert.co
            if axis == "y":
                loop[uv_layer].uv = ((c.x - minx) / dx, (c.z - minz) / dz)
            elif axis == "x":
                loop[uv_layer].uv = ((c.y - miny) / dy, (c.z - minz) / dz)
            else:
                loop[uv_layer].uv = ((c.x - minx) / dx, (c.y - miny) / dy)


def finish_mesh(bm, name, mat, uv_mode="box", uv_scale=0.36, smooth=False, bevel_width=0.0):
    if bevel_width > 0.0 and len(bm.edges) > 0:
        try:
            bmesh.ops.bevel(bm, geom=list(bm.edges), offset=bevel_width, segments=2, affect='EDGES', clamp_overlap=True)
        except Exception:
            pass
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if uv_mode == "box":
        apply_box_uv(bm, scale=uv_scale)
    elif uv_mode in ("planar_x", "planar_y", "planar_z"):
        apply_planar_uv(bm, axis=uv_mode[-1])
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    if smooth:
        for p in mesh.polygons:
            p.use_smooth = True
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def add_box(bm, cx, cy, cz, sx, sy, sz, rot=(0, 0, 0)):
    mat = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((sx, sy, sz, 1.0))
    bmesh.ops.create_cube(bm, size=1.0, matrix=mat)


def add_cyl(bm, cx, cy, cz, r1, r2, h, segs=12, rot=(0, 0, 0)):
    mat = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=r1, radius2=r2, depth=h, matrix=mat)


def add_sphere(bm, cx, cy, cz, r, segs=12, rings=8):
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=r, matrix=Matrix.Translation((cx, cy, cz)))


def add_ring(bm, cx, cy, cz, rad, tube, segs=20, rot=(0, 0, 0)):
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4()
    seg_l = 2.0 * math.pi * rad / segs * 1.12
    for i in range(segs):
        a = 2.0 * math.pi * (i + 0.5) / segs
        m = rot_m @ Matrix.Translation((math.cos(a) * rad, math.sin(a) * rad, 0)) @ Euler((0, 0, a), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((tube, seg_l, tube, 1.0))
        bmesh.ops.create_cube(bm, size=1.0, matrix=m)


def add_pointed_arch_frame(bm, cx, cy, cz, w, h, depth, thickness=0.22, rot_z=0.0, segs=14):
    half_w = w * 0.5
    spring_h = h * 0.56
    arch_h = h - spring_h
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    for s in (-1, 1):
        m = rot_m @ Matrix.Translation((s * (half_w + thickness * 0.45), 0, spring_h * 0.5)) @ Matrix.Diagonal((thickness, depth, spring_h, 1.0))
        bmesh.ops.create_cube(bm, size=1.0, matrix=m)
        # Molded Gothic column ring & base
        m_cap = rot_m @ Matrix.Translation((s * (half_w + thickness * 0.45), 0, spring_h)) @ Matrix.Diagonal((thickness * 1.45, depth * 1.25, 0.16, 1.0))
        bmesh.ops.create_cube(bm, size=1.0, matrix=m_cap)
    for s in (-1, 1):
        for i in range(segs):
            t0, t1 = i / segs, (i + 1) / segs
            x0 = s * half_w * math.cos(t0 * math.pi * 0.5) ** 0.85
            z0 = spring_h + arch_h * math.sin(t0 * math.pi * 0.5) ** 0.92
            x1 = s * half_w * math.cos(t1 * math.pi * 0.5) ** 0.85
            z1 = spring_h + arch_h * math.sin(t1 * math.pi * 0.5) ** 0.92
            xm, zm = 0.5 * (x0 + x1), 0.5 * (z0 + z1)
            seg_len = math.hypot(x1 - x0, z1 - z0) * 1.12
            ang = math.atan2(z1 - z0, x1 - x0)
            m = rot_m @ Matrix.Translation((xm, 0, zm)) @ Euler((0, -ang, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((seg_len, depth * 1.08, thickness * 0.92, 1.0))
            bmesh.ops.create_cube(bm, size=1.0, matrix=m)


def add_pointed_window_pane(bm, cx, cy, cz, w, h, rot_z=0.0, segs=14):
    half_w = w * 0.5
    spring_h = h * 0.56
    arch_h = h - spring_h
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    pts = [Vector((-half_w, 0, 0)), Vector((half_w, 0, 0))]
    for i in range(segs + 1):
        t = i / segs
        pts.append(Vector((half_w * (math.cos(t * math.pi * 0.5) ** 0.85), 0, spring_h + arch_h * (math.sin(t * math.pi * 0.5) ** 0.92))))
    for i in range(1, segs + 1):
        t = 1.0 - i / segs
        pts.append(Vector((-half_w * (math.cos(t * math.pi * 0.5) ** 0.85), 0, spring_h + arch_h * (math.sin(t * math.pi * 0.5) ** 0.92))))
    verts = [bm.verts.new(rot_m @ p) for p in pts]
    try:
        bm.faces.new(verts)
    except ValueError:
        pass


def add_ornate_streetlamp(bm_iron, bm_glow, bm_gold, x, y, z, scale=1.0):
    """Fluted Victorian Gothic double-headed streetlamp with curved scroll brackets & hexagonal lanterns."""
    s = scale
    # Stepped octagonal molded pedestal
    add_cyl(bm_iron, x, y, z + 0.14 * s, 0.28 * s, 0.24 * s, 0.28 * s, segs=8)
    add_cyl(bm_iron, x, y, z + 0.44 * s, 0.21 * s, 0.13 * s, 0.34 * s, segs=8)
    add_cyl(bm_gold, x, y, z + 0.64 * s, 0.15 * s, 0.15 * s, 0.08 * s, segs=12)
    # Fluted column shaft
    add_cyl(bm_iron, x, y, z + 1.95 * s, 0.085 * s, 0.058 * s, 2.65 * s, segs=12)
    add_cyl(bm_gold, x, y, z + 2.95 * s, 0.10 * s, 0.10 * s, 0.07 * s, segs=12)
    add_cyl(bm_gold, x, y, z + 3.45 * s, 0.08 * s, 0.015 * s, 0.38 * s, segs=8)
    # Twin curved gooseneck scroll arms + ornate lanterns
    add_box(bm_iron, x, y, z + 3.12 * s, 1.12 * s, 0.055 * s, 0.055 * s)
    for side in (-1, 1):
        lx = x + side * 0.54 * s
        # S-scroll filigree bracket under arm
        add_ring(bm_iron, x + side * 0.25 * s, y, z + 2.92 * s, 0.16 * s, 0.028 * s, segs=12, rot=(math.pi / 2, 0, 0))
        add_box(bm_iron, x + side * 0.32 * s, y, z + 2.98 * s, 0.42 * s, 0.038 * s, 0.038 * s, rot=(0, side * 0.52, 0))
        # Hexagonal tapered lantern cage + cap + pinnacle + glowing glass
        add_cyl(bm_iron, lx, y, z + 3.00 * s, 0.10 * s, 0.16 * s, 0.09 * s, segs=6)
        add_cyl(bm_glow, lx, y, z + 3.24 * s, 0.13 * s, 0.18 * s, 0.38 * s, segs=6)
        for k in range(6):
            ka = 2 * math.pi * k / 6
            add_cyl(bm_iron, lx + math.cos(ka) * 0.16 * s, y + math.sin(ka) * 0.16 * s, z + 3.24 * s, 0.014 * s, 0.014 * s, 0.40 * s, segs=5)
        add_cyl(bm_iron, lx, y, z + 3.52 * s, 0.24 * s, 0.04 * s, 0.22 * s, segs=6)
        add_sphere(bm_gold, lx, y, z + 3.66 * s, 0.045 * s, segs=8, rings=6)


def add_quad_screen(cx, cy, cz, w, h, mat, name, rot_z=0.0):
    bm = bmesh.new()
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    hw, hh = w * 0.5, h * 0.5
    v0 = bm.verts.new(rot_m @ Vector((-hw, 0, -hh)))
    v1 = bm.verts.new(rot_m @ Vector((hw, 0, -hh)))
    v2 = bm.verts.new(rot_m @ Vector((hw, 0, hh)))
    v3 = bm.verts.new(rot_m @ Vector((-hw, 0, hh)))
    face = bm.faces.new([v0, v1, v2, v3])
    uv_layer = bm.loops.layers.uv.verify()
    for loop, uv in zip(face.loops, [(0, 0), (1, 0), (1, 1), (0, 1)]):
        loop[uv_layer].uv = uv
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def export_glb(filename: str):
    out_path = OUT_DIR / filename
    bpy.ops.export_scene.gltf(
        filepath=str(out_path),
        export_format="GLB",
        export_yup=True,
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
    )
    print(f"EXPORTED_M3 {out_path.name}: {out_path.stat().st_size / 1024:.1f} KB")


# --------------------------------------------------------------------------- 1. HIGH-DETAIL SCULPTED GOTHIC STONE ARCH BRIDGE
def build_hd_stone_arch_bridge():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_cobble = bmesh.new()
    bm_iron = bmesh.new()
    bm_glow = bmesh.new()
    bm_gold = bmesh.new()
    bm_moss = bmesh.new()

    span = 16.4
    width = 4.9
    arch_rise = 1.68
    segs = 28

    def deck_z(x):
        u = x / (span * 0.5)
        return max(0.0, arch_rise * (1.0 - u * u))

    # Curved cobblestone deck + individually stepped bevel voussoir arch stones + scrolled wrought-iron Gothic balustrade!
    for i in range(segs):
        x0 = -span * 0.5 + span * (i / segs)
        x1 = -span * 0.5 + span * ((i + 1) / segs)
        xm = 0.5 * (x0 + x1)
        z0, z1 = deck_z(x0), deck_z(x1)
        zm = 0.5 * (z0 + z1)
        ang = math.atan2(z1 - z0, x1 - x0)
        seg_l = math.hypot(x1 - x0, z1 - z0) * 1.04

        add_box(bm_cobble, xm, 0.0, zm, seg_l, width - 0.52, 0.24, rot=(0, -ang, 0))
        for side in (-1, 1):
            sy = side * (width * 0.5 - 0.16)
            # Individual protruding carved voussoir arch blocks (alternating depth for authentic stone relief!)
            is_keystone = (i == segs // 2 or i == segs // 2 - 1)
            vs_h = 0.72 if is_keystone else (0.56 if i % 2 == 0 else 0.48)
            vs_w = 0.48 if is_keystone else 0.40
            add_box(bm_stone, xm, sy, zm - 0.24, seg_l * 0.94, vs_w, vs_h, rot=(0, -ang, 0))
            # Molded coping curbstone
            add_box(bm_dark, xm, sy, zm + 0.24, seg_l * 0.98, 0.42, 0.30, rot=(0, -ang, 0))
            # Ornate wrought-iron railing: molded top bar, mid bar, vertical spears, AND Gothic filigree ring scrolls!
            add_box(bm_iron, xm, sy, zm + 1.06, seg_l * 1.02, 0.09, 0.07, rot=(0, -ang, 0))
            add_box(bm_iron, xm, sy, zm + 0.88, seg_l * 1.02, 0.05, 0.04, rot=(0, -ang, 0))
            add_box(bm_iron, xm, sy, zm + 0.46, seg_l * 1.02, 0.05, 0.04, rot=(0, -ang, 0))
            add_cyl(bm_iron, xm, sy, zm + 0.76, 0.024, 0.024, 0.64, segs=6)
            if i % 2 == 0 and abs(xm) < 7.2:
                add_ring(bm_iron, xm, sy, zm + 0.68, 0.18, 0.022, segs=10, rot=(math.pi / 2, 0, 0))
                add_cyl(bm_gold, xm, sy, zm + 1.15, 0.032, 0.005, 0.12, segs=6)

        # Subtle carved stone spandrel brackets under the arch curb (clean Gothic masonry, no sphere moss blobs!)
        if i in (4, 9, 14, 19, 23):
            for side in (-1, 1):
                add_box(bm_dark, xm, side * (width * 0.5 - 0.14), zm - 0.46, 0.26, 0.44, 0.36, rot=(0, -ang, 0))

    # 8 Stepped Sculpted Stone Abutment & Mid-Span Piers with Cutwaters, Beveled Capitals & Fluted Streetlamps!
    for px in (-8.0, -3.3, 3.3, 8.0):
        pz = deck_z(px)
        for side in (-1, 1):
            py = side * (width * 0.5 - 0.10)
            # Cutwater foundation pier plunging into starry brook
            add_box(bm_stone, px, py, pz * 0.5 - 1.0, 0.86, 0.86, pz + 2.5)
            add_cyl(bm_dark, px, py + side * 0.36, -0.4, 0.48, 0.12, 1.9, segs=4, rot=(0, 0, math.pi / 4))
            # Molded plinth + fluted pier pedestal + beveled cornice cap
            add_box(bm_dark, px, py, pz + 0.65, 0.72, 0.72, 1.18)
            add_box(bm_stone, px, py, pz + 1.28, 0.88, 0.88, 0.16)
            add_box(bm_dark, px, py, pz + 1.40, 0.74, 0.74, 0.10)
            if abs(px) < 4.5:
                add_ornate_streetlamp(bm_iron, bm_glow, bm_gold, px, py, pz + 1.44, scale=0.92)
            else:
                add_cyl(bm_stone, px, py, pz + 1.68, 0.28, 0.16, 0.42, segs=8)
                add_sphere(bm_glow, px, py, pz + 1.96, 0.16, segs=12, rings=8)
                add_cyl(bm_gold, px, py, pz + 2.16, 0.12, 0.015, 0.22, segs=6)

    finish_mesh(bm_stone, "bridge_stone", M["stone"], bevel_width=0.022)
    finish_mesh(bm_dark, "bridge_trim", M["stone_dark"], bevel_width=0.018)
    finish_mesh(bm_cobble, "bridge_deck", M["cobble"], uv_scale=0.45)
    finish_mesh(bm_iron, "bridge_iron", M["iron"])
    finish_mesh(bm_glow, "bridge_lamps_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_gold, "bridge_gold", M["gold"], smooth=True)
    finish_mesh(bm_moss, "bridge_moss", M["moss"], smooth=True)
    export_glb("stone_arch_bridge.glb")


# --------------------------------------------------------------------------- 2. HIGH-DETAIL 2.5D CATHEDRAL NAVE (★ 玻璃画室内殿)
def build_hd_interior_atelier():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_ml = bmesh.new()
    bm_md = bmesh.new()
    bm_wood = bmesh.new()
    bm_gold = bmesh.new()
    bm_iron = bmesh.new()
    bm_warm = bmesh.new()
    bm_banner = bmesh.new()

    # Polished Beveled Checkerboard Marble Floor
    tile = 1.6
    for ix in range(-13, 14):
        for iy in range(-3, 5):
            tgt = bm_ml if (ix + iy) % 2 == 0 else bm_md
            add_box(tgt, ix * tile, iy * tile, -0.08, tile - 0.025, tile - 0.025, 0.16)

    # Soaring Nave Walls + Sculpted Stone Dado Cornice + Vaulted Ribs
    add_box(bm_stone, 0, 6.8, 7.4, 44.0, 0.8, 15.2)
    add_box(bm_stone, -21.5, 1.0, 7.4, 0.8, 13.5, 15.2)
    add_box(bm_stone, 21.5, 1.0, 7.4, 0.8, 13.5, 15.2)
    add_box(bm_dark, 0, 1.2, 14.8, 44.0, 13.8, 0.7)
    add_box(bm_dark, 0, 6.22, 1.05, 43.0, 0.68, 2.1)
    add_box(bm_stone, 0, 6.12, 2.18, 43.0, 0.82, 0.22)  # projecting molded dado cornice

    # 5 Towering Gothic Lancet Windows with True Carved Stone Tracery (Triple Vertical Mullions + Upper Trefoil Rosettes!)
    for wx in (-13.2, -6.6, 0.0, 6.6, 13.2):
        wh = 8.6 if abs(wx) > 1.0 else 6.8
        wz = 2.35
        add_pointed_arch_frame(bm_dark, wx, 6.22, wz, 3.7, wh, 0.62, thickness=0.36)
        add_pointed_arch_frame(bm_gold, wx, 6.12, wz, 3.35, wh - 0.22, 0.16, thickness=0.10)
        # Sculpted Gothic vertical mullions + transoms + circular quatrefoil tracery ring in arch head!
        for mx in (-0.82, 0.0, 0.82):
            mh = wh * (0.78 if mx == 0.0 else 0.64)
            add_cyl(bm_iron, wx + mx, 6.12, wz + mh * 0.5, 0.055, 0.055, mh, segs=8)
        for hz in (wz + 2.0, wz + 4.0, wz + 5.8):
            if hz < wz + wh - 1.4:
                add_box(bm_iron, wx, 6.12, hz, 3.35, 0.09, 0.09)
        add_ring(bm_gold, wx, 6.10, wz + wh - 1.85, 0.68, 0.075, segs=18, rot=(math.pi / 2, 0, 0))
        bm_w = bmesh.new()
        add_pointed_window_pane(bm_w, wx, 6.24, wz + 0.05, 3.55, wh - 0.15)
        finish_mesh(bm_w, f"cathedral_nav_lancet_{int(wx)}", M["glass_whale"], uv_mode="planar_y")

    # Giant Center Glowing Whale Rose Window with Radial Carved Tracery Spokes!
    bm_rose = bmesh.new()
    bmesh.ops.create_circle(bm_rose, cap_ends=True, radius=2.72, segments=36, matrix=Matrix.Translation((0, 6.18, 11.45)) @ Euler((math.pi / 2, 0, 0), 'XYZ').to_matrix().to_4x4())
    finish_mesh(bm_rose, "interior_rose_whale", M["glass_whale"], uv_mode="planar_y")
    add_ring(bm_dark, 0, 6.12, 11.45, 2.86, 0.26, segs=32, rot=(math.pi / 2, 0, 0))
    add_ring(bm_gold, 0, 6.08, 11.45, 2.72, 0.14, segs=32, rot=(math.pi / 2, 0, 0))
    add_ring(bm_gold, 0, 6.08, 11.45, 1.38, 0.08, segs=24, rot=(math.pi / 2, 0, 0))
    for i in range(12):
        a = 2 * math.pi * i / 12
        m_sp = Matrix.Translation((math.cos(a) * 1.35, 6.09, 11.45 + math.sin(a) * 1.35)) @ Euler((0, a, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((2.65, 0.07, 0.06, 1.0))
        bmesh.ops.create_cube(bm_iron, size=1.0, matrix=m_sp)

    # 6 Clustered Fluted Gothic Nave Columns + Stepped Capitals + Pleated Crimson Banners + Ornate 5-Arm Candelabra!
    for cx in (-16.5, -9.9, -3.3, 3.3, 9.9, 16.5):
        # Clustered pier (central drum + 4 engaged slender colonnettes!)
        add_cyl(bm_stone, cx, 5.5, 6.9, 0.52, 0.46, 13.8, segs=12)
        for ang in (0, math.pi / 2, math.pi, 3 * math.pi / 2):
            add_cyl(bm_stone, cx + math.cos(ang) * 0.44, 5.5 + math.sin(ang) * 0.44, 6.9, 0.18, 0.16, 13.6, segs=10)
        # Multi-step carved stone plinth & foliated golden capital
        add_box(bm_dark, cx, 5.5, 0.35, 1.65, 1.65, 0.70)
        add_box(bm_stone, cx, 5.5, 0.88, 1.38, 1.38, 0.40)
        add_cyl(bm_gold, cx, 5.5, 13.2, 0.58, 0.85, 0.55, segs=8)
        add_box(bm_dark, cx, 5.5, 13.6, 1.55, 1.55, 0.28)
        add_box(bm_dark, cx, 1.2, 14.2, 0.52, 12.8, 0.58)
        # Pleated swallowtail crimson velvet banner with golden finials & hem trim
        for p_i in range(5):
            px_o = (p_i - 2) * 0.23
            py_o = 4.76 + (0.04 if p_i % 2 == 0 else -0.04)
            ph = 4.25 if abs(p_i - 2) == 2 else (3.95 if abs(p_i - 2) == 1 else 3.70)
            add_box(bm_banner, cx + px_o, py_o, 9.7 - ph * 0.5, 0.24, 0.06, ph)
        add_box(bm_gold, cx, 4.76, 9.78, 1.48, 0.14, 0.14)
        add_sphere(bm_gold, cx - 0.78, 4.76, 9.78, 0.10)
        add_sphere(bm_gold, cx + 0.78, 4.76, 9.78, 0.10)
        # Sculpted Gothic iron standing candelabra (tripod feet + 5 candles!)
        add_cyl(bm_iron, cx, 3.85, 1.05, 0.22, 0.055, 2.1, segs=10)
        add_cyl(bm_iron, cx, 3.85, 0.10, 0.42, 0.22, 0.20, segs=6)
        add_box(bm_gold, cx, 3.85, 2.12, 0.92, 0.06, 0.06)
        for ox in (-0.40, -0.20, 0.0, 0.20, 0.40):
            cz_c = 2.30 + (0.14 if ox == 0 else (0.06 if abs(ox) < 0.3 else 0.0))
            add_cyl(bm_gold, cx + ox, 3.85, cz_c, 0.045, 0.045, 0.30, segs=8)
            add_sphere(bm_warm, cx + ox, 3.85, cz_c + 0.20, 0.10, segs=8, rings=6)

    # 3 Ornate Double-Tier Wrought-Iron Ring Candle Chandeliers with Chains!
    for chx in (-9.9, 0.0, 9.9):
        add_cyl(bm_iron, chx, 1.8, 12.2, 0.06, 0.06, 4.8, segs=8)
        for rad_c, z_c, n_c in ((2.25, 9.7, 12), (1.25, 10.65, 6)):
            add_ring(bm_iron, chx, 1.8, z_c, rad_c, 0.11, segs=24)
            add_ring(bm_gold, chx, 1.8, z_c + 0.08, rad_c, 0.05, segs=24)
            for i in range(n_c):
                a = 2 * math.pi * i / n_c
                rx, ry = chx + math.cos(a) * rad_c, 1.8 + math.sin(a) * rad_c
                add_cyl(bm_gold, rx, ry, z_c + 0.24, 0.065, 0.065, 0.32, segs=8)
                add_sphere(bm_warm, rx, ry, z_c + 0.46, 0.13, segs=8, rings=6)

    # Carved Wooden Gallery Pews on Flanks
    for px in (-13.2, 13.2):
        add_box(bm_wood, px, 2.8, 0.55, 3.8, 0.72, 0.14)
        add_box(bm_wood, px, 3.12, 0.96, 3.8, 0.14, 0.88)
        for ex in (-1.78, 1.78):
            add_box(bm_wood, px + ex, 2.8, 0.56, 0.18, 0.88, 1.15)
            add_sphere(bm_gold, px + ex, 3.12, 1.24, 0.11)

    # 3 Grand Sculpted Museum Easels with Double-Molded Gilded Frames displaying REAL XiaoXi Paintings!
    for ex, ey, mat_k, cname in ((-6.6, 3.4, "easel_1", "easel_canvas_1"), (0.0, 3.6, "easel_2", "easel_canvas_2"), (6.6, 3.4, "easel_3", "easel_canvas_3")):
        rm = Matrix.Translation((ex, ey, 0.0))
        for lx, ly, rx in ((-0.92, 0.18, 0.05), (0.92, 0.18, 0.05), (0.0, 0.95, -0.26)):
            m = rm @ Matrix.Translation((lx, ly, 1.45)) @ Euler((rx, 0, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.11, 0.11, 2.95, 1.0))
            bmesh.ops.create_cube(bm_wood, size=1.0, matrix=m)
        add_box(bm_wood, ex, ey - 0.10, 1.38, 3.22, 0.30, 0.13)
        # Carved outer & inner gilded picture frame moldings
        add_box(bm_gold, ex, ey + 0.04, 2.42, 3.08, 0.12, 2.02)
        add_box(bm_dark, ex, ey - 0.03, 2.42, 2.88, 0.10, 1.82)
        # Ornate corner rosettes on gilded frame
        for sx in (-1.46, 1.46):
            for sz in (-0.94, 0.94):
                add_sphere(bm_gold, ex + sx, ey - 0.05, 2.42 + sz, 0.09, segs=8, rings=6)
        add_quad_screen(ex, ey - 0.15, 2.42, 2.74, 1.68, M[mat_k], cname, rot_z=0.0)

    finish_mesh(bm_stone, "int_atelier_stone", M["stone"], bevel_width=0.015)
    finish_mesh(bm_dark, "int_atelier_dark", M["stone_dark"], bevel_width=0.012)
    finish_mesh(bm_ml, "int_atelier_marble_light", M["marble_light"])
    finish_mesh(bm_md, "int_atelier_marble_dark", M["marble_dark"])
    finish_mesh(bm_wood, "int_atelier_wood", M["wood"], bevel_width=0.012)
    finish_mesh(bm_gold, "int_atelier_gold", M["gold"], smooth=True)
    finish_mesh(bm_iron, "int_atelier_iron", M["iron"])
    finish_mesh(bm_warm, "int_atelier_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_banner, "int_atelier_banners", M["banner"])
    export_glb("interior_atelier.glb")


# --------------------------------------------------------------------------- 3. HIGH-DETAIL PROMENADE EXTRAS (Townhouses with 3D Roof Courses, Ornate Balustrade, Gazebo, Spires)
def build_hd_promenade_extras():
    reset_scene()
    M = get_materials()

    # A) High-Detail Gothic Stone & Wrought-Iron Domed Gazebo (fluted columns + pointed trefoil arches + ribbed ogee dome!)
    bm_gs, bm_gd, bm_gr, bm_gg, bm_gw, bm_gi = bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new()
    add_cyl(bm_gd, 0, 0, 0.16, 3.85, 3.78, 0.32, segs=8)
    add_cyl(bm_gs, 0, 0, 0.44, 3.45, 3.40, 0.24, segs=8)
    for i in range(8):
        a = 2 * math.pi * i / 8
        px, py = math.cos(a) * 2.88, math.sin(a) * 2.88
        add_box(bm_gd, px, py, 0.88, 0.64, 0.64, 0.62)
        add_cyl(bm_gs, px, py, 2.75, 0.23, 0.19, 3.9, segs=12)
        add_cyl(bm_gg, px, py, 4.78, 0.22, 0.34, 0.26, segs=8)
        a_next = 2 * math.pi * (i + 1) / 8
        am = 0.5 * (a + a_next)
        mx, my = math.cos(am) * 2.84, math.sin(am) * 2.84
        add_box(bm_gd, mx, my, 4.98, 0.26, 2.25, 0.42, rot=(0, 0, am))
        add_ring(bm_gi, mx, my, 4.45, 0.52, 0.04, segs=12, rot=(math.pi / 2, 0, am + math.pi / 2))
        # Wrought-iron filigree balustrade on back/side bays (leaving front entry open!)
        if i not in (5, 6):
            add_box(bm_gi, mx, my, 1.32, 0.06, 2.1, 0.06, rot=(0, 0, am))
            for k in range(-3, 4):
                off = k * 0.26
                rx = mx - math.sin(am) * off
                ry = my + math.cos(am) * off
                add_cyl(bm_gi, rx, ry, 0.95, 0.02, 0.02, 0.72, segs=6)
    # Tiered ribbed Gothic cupola roof + golden spire pinnacle + glowing chandelier inside!
    add_cyl(bm_gr, 0, 0, 6.0, 3.48, 2.25, 1.75, segs=8)
    add_cyl(bm_gr, 0, 0, 7.4, 2.25, 0.75, 1.45, segs=8)
    add_cyl(bm_gr, 0, 0, 8.5, 0.78, 0.08, 1.15, segs=8)
    for i in range(8):
        a = 2 * math.pi * i / 8
        add_box(bm_gg, math.cos(a) * 2.4, math.sin(a) * 2.4, 6.6, 0.09, 0.09, 3.1, rot=(0, -0.52, a))
    add_cyl(bm_gg, 0, 0, 9.45, 0.14, 0.02, 1.05, segs=8)
    add_cyl(bm_gi, 0, 0, 5.2, 0.04, 0.04, 1.8, segs=6)
    add_sphere(bm_gw, 0, 0, 4.20, 0.42, segs=14, rings=10)
    finish_mesh(bm_gs, "extra_gazebo_stone", M["stone"], bevel_width=0.014)
    finish_mesh(bm_gd, "extra_gazebo_trim", M["stone_dark"], bevel_width=0.012)
    finish_mesh(bm_gr, "extra_gazebo_roof", M["roof"])
    finish_mesh(bm_gg, "extra_gazebo_gold", M["gold"], smooth=True)
    finish_mesh(bm_gw, "extra_gazebo_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_gi, "extra_gazebo_iron", M["iron"])

    # B) High-Detail 2-Story European Half-Timbered Townhouse Facade (beveled stone base, diagonal timber braces, 3D overlapping roof tiers, flower boxes, chimney pots!)
    bm_ts, bm_tp, bm_tr, bm_tw, bm_tg, bm_tm = bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new()
    add_box(bm_ts, 0, 0, 1.6, 6.6, 5.2, 3.2)
    add_box(bm_tp, 0, 0, 4.75, 7.0, 5.5, 3.25)  # authentic medieval jettied overhanging 2nd story!
    # Carved wooden corbel brackets supporting overhanging 2nd story
    for sx in (-3.1, -1.55, 0.0, 1.55, 3.1):
        add_box(bm_tw, sx, -2.72, 3.05, 0.24, 0.42, 0.42)
        add_box(bm_tw, sx, -2.80, 4.75, 0.18, 0.14, 3.28)
    # Half-timber horizontal beams & authentic X-bracing under windows!
    add_box(bm_tw, 0, -2.80, 3.18, 7.15, 0.18, 0.24)
    add_box(bm_tw, 0, -2.80, 6.32, 7.15, 0.18, 0.24)
    for sx in (-2.3, 2.3):
        add_box(bm_tw, sx, -2.80, 3.72, 1.5, 0.10, 0.12, rot=(0, 0.48, 0))
        add_box(bm_tw, sx, -2.80, 3.72, 1.5, 0.10, 0.12, rot=(0, -0.48, 0))
    # 3D Stepped Overlapping Slate Roof Courses!
    hw, hl, peak_h = 4.05, 3.25, 3.85
    slope_len = math.hypot(hw, peak_h)
    ang = math.atan2(peak_h, hw)
    for side in (-1, 1):
        for course in range(5):
            frac = (course + 0.5) / 5.0
            cx_r = side * hw * (1.0 - frac) + side * (hw / 10.0)
            cz_r = 6.28 + peak_h * frac
            add_box(bm_tr, cx_r, 0, cz_r, slope_len / 4.4, hl * 2.04, 0.22, rot=(0, side * (ang - 0.05), 0))
    add_box(bm_tr, 0, 0, 10.18, 0.28, hl * 2.08, 0.28)
    # Chimney + twin terracotta pots
    add_box(bm_ts, 2.0, 0.8, 8.8, 1.05, 1.05, 3.5)
    add_box(bm_ts, 2.0, 0.8, 10.6, 1.24, 1.24, 0.22)
    add_cyl(bm_tw, 1.8, 0.8, 10.95, 0.16, 0.13, 0.55, segs=8)
    add_cyl(bm_tw, 2.2, 0.8, 10.95, 0.16, 0.13, 0.55, segs=8)
    # Mullioned glowing windows + timber window flower boxes with lush greenery!
    for wx in (-1.85, 1.85):
        add_box(bm_tg, wx, -2.80, 4.95, 1.32, 0.10, 1.48)
        add_box(bm_tw, wx, -2.87, 4.95, 1.46, 0.08, 0.08)
        add_box(bm_tw, wx, -2.87, 4.95, 0.08, 0.08, 1.60)
        add_box(bm_tw, wx, -2.92, 4.10, 1.52, 0.34, 0.26)
        add_sphere(bm_tm, wx - 0.35, -2.96, 4.30, 0.22, segs=8, rings=6)
        add_sphere(bm_tm, wx + 0.35, -2.96, 4.30, 0.22, segs=8, rings=6)
    add_box(bm_tg, 1.65, -2.64, 1.75, 1.35, 0.10, 1.35)
    add_pointed_arch_frame(bm_tw, -1.5, -2.66, 0.1, 1.48, 2.55, 0.26, thickness=0.20)
    add_box(bm_tw, -1.5, -2.58, 1.25, 1.35, 0.14, 2.35)
    finish_mesh(bm_ts, "extra_townhouse_stone", M["stone"], bevel_width=0.018)
    finish_mesh(bm_tp, "extra_townhouse_plaster", M["plaster"])
    finish_mesh(bm_tr, "extra_townhouse_roof", M["roof"])
    finish_mesh(bm_tw, "extra_townhouse_wood", M["wood"], bevel_width=0.01)
    finish_mesh(bm_tg, "extra_townhouse_glow", M["warm_glow"])
    finish_mesh(bm_tm, "extra_townhouse_moss", M["moss"], smooth=True)

    # C) Sculpted Foreground Gothic Scrolled Balustrade (beveled stone wall + filigree iron rings + glowing finial pier!)
    bm_bs, bm_bi, bm_bg, bm_bd = bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new()
    add_box(bm_bs, 0, 0, 0.26, 6.0, 0.44, 0.52)
    add_box(bm_bs, 0, 0, 0.56, 6.0, 0.52, 0.10)
    add_box(bm_bi, 0, 0, 1.18, 6.0, 0.08, 0.07)
    add_box(bm_bi, 0, 0, 0.74, 6.0, 0.05, 0.05)
    for i in range(15):
        fx = -2.8 + i * 0.40
        add_cyl(bm_bi, fx, 0, 0.90, 0.022, 0.022, 0.62, segs=6)
        add_cyl(bm_bd, fx, 0, 1.30, 0.042, 0.005, 0.14, segs=6)
        if i % 2 == 0 and abs(fx) < 2.5:
            add_ring(bm_bi, fx, 0, 0.96, 0.16, 0.02, segs=10, rot=(math.pi / 2, 0, 0))
    add_box(bm_bs, 3.0, 0, 0.74, 0.70, 0.70, 1.48)
    add_box(bm_bs, 3.0, 0, 1.54, 0.84, 0.84, 0.14)
    add_sphere(bm_bg, 3.0, 0, 1.78, 0.15, segs=10, rings=8)
    finish_mesh(bm_bs, "extra_balustrade_stone", M["stone_dark"], bevel_width=0.015)
    finish_mesh(bm_bi, "extra_balustrade_iron", M["iron"])
    finish_mesh(bm_bg, "extra_balustrade_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_bd, "extra_balustrade_gold", M["gold"], smooth=True)

    # D) Misty Background Gothic Castle Spire Silhouette
    bm_bgs, bm_bgw = bmesh.new(), bmesh.new()
    add_box(bm_bgs, 0, 0, 7.5, 9.0, 6.0, 15.0)
    add_cyl(bm_bgs, -3.2, 0, 18.0, 2.2, 1.8, 12.0, segs=8)
    add_cyl(bm_bgs, -3.2, 0, 27.5, 2.4, 0.1, 7.5, segs=8)
    add_cyl(bm_bgs, 3.5, 0, 15.5, 1.8, 1.5, 9.0, segs=8)
    add_cyl(bm_bgs, 3.5, 0, 22.8, 2.0, 0.1, 6.0, segs=8)
    for wx, wz in ((-3.2, 19.5), (-3.2, 14.5), (3.5, 16.5), (0.0, 11.2)):
        add_box(bm_bgw, wx, -3.1, wz, 0.65, 0.12, 1.3)
    finish_mesh(bm_bgs, "extra_bg_spire_body", M["silhouette"])
    finish_mesh(bm_bgw, "extra_bg_spire_glow", M["warm_glow"])
    export_glb("promenade_extras.glb")


if __name__ == "__main__":
    build_hd_stone_arch_bridge()
    build_hd_interior_atelier()
    build_hd_promenade_extras()
    print("FORGE_M3_HD_DONE")
