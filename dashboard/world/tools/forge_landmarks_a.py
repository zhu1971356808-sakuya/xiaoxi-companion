#!/usr/bin/env python3
"""
Headless Blender 5.3 Architectural Asset Forge — Part A
Builds 5 hero Gothic-Fantasy x Deep-Sea Starlight 3D landmarks with real pointed arches,
beveled stone masonry, wrought-iron railings, gabled slate roofs, glowing whale stained-glass,
and crisp world-space box-projected UVs, exporting compact .glb files:
  1. stone_arch_bridge.glb      (汐光石拱桥 + 双头暖光路灯)
  2. glass_atelier_cathedral.glb (★ 玻璃穹顶大教堂画室)
  3. stargazer_clocktower.glb   (★ 观星钟楼 + 动态旋转星环)
  4. cozy_whale_cottage.glb     (★ 鱼鱼温馨小屋)
  5. cliff_lighthouse.glb       (★ 悬崖海边灯塔 + 旋转灯头 + 海景铁艺凉亭)
"""
import math
import os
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
        "stone": make_mat("mat_stone", (0.76, 0.77, 0.84), rough=0.78),
        "stone_dark": make_mat("mat_stone_dark", (0.45, 0.47, 0.56), rough=0.82),
        "cobble": make_mat("mat_cobble", (0.62, 0.64, 0.72), rough=0.68),
        "roof": make_mat("mat_roof", (0.26, 0.28, 0.44), rough=0.58),
        "wood": make_mat("mat_wood", (0.38, 0.24, 0.16), rough=0.72),
        "plaster": make_mat("mat_plaster", (0.90, 0.87, 0.82), rough=0.82),
        "iron": make_mat("mat_iron", (0.14, 0.16, 0.22), rough=0.35, metal=0.82),
        "gold": make_mat("mat_gold", (0.88, 0.72, 0.34), rough=0.28, metal=0.88),
        "glass_whale": make_mat("mat_glass_whale", (0.35, 0.72, 0.95), rough=0.18, emit_color=(0.35, 0.76, 1.0), emit_strength=2.2),
        "warm_glow": make_mat("mat_warm_glow", (1.0, 0.86, 0.56), rough=0.15, emit_color=(1.0, 0.78, 0.38), emit_strength=3.6),
        "cyan_glow": make_mat("mat_cyan_glow", (0.45, 0.92, 1.0), rough=0.15, emit_color=(0.28, 0.88, 1.0), emit_strength=3.2),
        "glass_clear": make_mat("mat_glass_clear", (0.68, 0.84, 0.96), rough=0.12, metal=0.12),
        "banner": make_mat("mat_banner", (0.58, 0.16, 0.28), rough=0.85),
    }


def apply_box_uv(bm, scale=0.32):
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


def apply_planar_uv(bm, axis="y", bounds=None):
    """Map a stained-glass window quad/disc cleanly 0..1 so the whale motif centers perfectly."""
    uv_layer = bm.loops.layers.uv.verify()
    xs, ys, zs = [v.co.x for v in bm.verts], [v.co.y for v in bm.verts], [v.co.z for v in bm.verts]
    if not xs:
        return
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    minz, maxz = min(zs), max(zs)
    dx = max(1e-4, maxx - minx)
    dy = max(1e-4, maxy - miny)
    dz = max(1e-4, maxz - minz)
    for face in bm.faces:
        for loop in face.loops:
            c = loop.vert.co
            if axis == "y":
                u = (c.x - minx) / dx
                v = (c.z - minz) / dz
            elif axis == "x":
                u = (c.y - miny) / dy
                v = (c.z - minz) / dz
            else:
                u = (c.x - minx) / dx
                v = (c.y - miny) / dy
            loop[uv_layer].uv = (u, v)


def finish_mesh(bm, name, mat, parent=None, uv_mode="box", uv_scale=0.32, smooth=False):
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
    if parent is not None:
        obj.parent = parent
    return obj


def add_box(bm, cx, cy, cz, sx, sy, sz, rot=(0, 0, 0)):
    mat = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((sx, sy, sz, 1.0))
    bmesh.ops.create_cube(bm, size=1.0, matrix=mat)


def add_cyl(bm, cx, cy, cz, r1, r2, h, segs=12, rot=(0, 0, 0)):
    mat = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=r1, radius2=r2, depth=h, matrix=mat)


def add_sphere(bm, cx, cy, cz, r, segs=12, rings=8):
    mat = Matrix.Translation((cx, cy, cz))
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=r, matrix=mat)


def add_pointed_arch_frame(bm, cx, cy, cz, w, h, depth, thickness=0.22, rot_z=0.0, segs=10):
    """Build a crisp Gothic ogive pointed arch stone surround."""
    half_w = w * 0.5
    spring_h = h * 0.56
    arch_h = h - spring_h
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    # Left & right jamb pillars
    for s in (-1, 1):
        m = rot_m @ Matrix.Translation((s * (half_w + thickness * 0.45), 0, spring_h * 0.5)) @ Matrix.Diagonal((thickness, depth, spring_h, 1.0))
        bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    # Pointed arch voussoir segments on left & right sides
    for s in (-1, 1):
        for i in range(segs):
            t0 = i / segs
            t1 = (i + 1) / segs
            tm = 0.5 * (t0 + t1)
            # Parametric pointed ogive curve from (half_w, spring_h) to (0, h)
            x0 = s * half_w * math.cos(t0 * math.pi * 0.5) ** 0.85
            z0 = spring_h + arch_h * math.sin(t0 * math.pi * 0.5) ** 0.92
            x1 = s * half_w * math.cos(t1 * math.pi * 0.5) ** 0.85
            z1 = spring_h + arch_h * math.sin(t1 * math.pi * 0.5) ** 0.92
            xm, zm = 0.5 * (x0 + x1), 0.5 * (z0 + z1)
            seg_len = math.hypot(x1 - x0, z1 - z0) * 1.12
            ang = math.atan2(z1 - z0, x1 - x0)
            m = rot_m @ Matrix.Translation((xm, 0, zm)) @ Euler((0, -ang, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((seg_len, depth * 1.06, thickness * 0.92, 1.0))
            bmesh.ops.create_cube(bm, size=1.0, matrix=m)


def add_pointed_window_pane(bm, cx, cy, cz, w, h, rot_z=0.0, segs=10):
    """Flat Gothic pointed lancet window pane for emissive whale stained glass."""
    half_w = w * 0.5
    spring_h = h * 0.56
    arch_h = h - spring_h
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    pts = [Vector((-half_w, 0, 0)), Vector((half_w, 0, 0))]
    # Right side up to apex
    for i in range(segs + 1):
        t = i / segs
        x = half_w * (math.cos(t * math.pi * 0.5) ** 0.85)
        z = spring_h + arch_h * (math.sin(t * math.pi * 0.5) ** 0.92)
        pts.append(Vector((x, 0, z)))
    # Left side down from apex
    for i in range(1, segs + 1):
        t = 1.0 - i / segs
        x = -half_w * (math.cos(t * math.pi * 0.5) ** 0.85)
        z = spring_h + arch_h * (math.sin(t * math.pi * 0.5) ** 0.92)
        pts.append(Vector((x, 0, z)))
    verts = [bm.verts.new(rot_m @ p) for p in pts]
    try:
        bm.faces.new(verts)
    except ValueError:
        pass


def add_double_streetlamp(bm_iron, bm_glow, bm_gold, x, y, z, scale=1.0):
    """Victorian Gothic double-headed glowing streetlamp (signature detail from video!)."""
    s = scale
    add_cyl(bm_iron, x, y, z + 0.28 * s, 0.22 * s, 0.14 * s, 0.56 * s, segs=8)
    add_cyl(bm_iron, x, y, z + 1.85 * s, 0.08 * s, 0.055 * s, 2.75 * s, segs=8)
    add_cyl(bm_gold, x, y, z + 0.62 * s, 0.13 * s, 0.10 * s, 0.10 * s, segs=8)
    add_cyl(bm_gold, x, y, z + 3.25 * s, 0.09 * s, 0.02 * s, 0.24 * s, segs=8)
    # Crossbar & twin lanterns
    add_box(bm_iron, x, y, z + 3.05 * s, 0.95 * s, 0.06 * s, 0.06 * s)
    for side in (-1, 1):
        lx = x + side * 0.46 * s
        # Scroll bracket
        add_box(bm_iron, x + side * 0.24 * s, y, z + 2.92 * s, 0.36 * s, 0.04 * s, 0.04 * s, rot=(0, side * 0.45, 0))
        # Lantern cap + base
        add_cyl(bm_iron, lx, y, z + 3.38 * s, 0.20 * s, 0.03 * s, 0.18 * s, segs=6)
        add_cyl(bm_iron, lx, y, z + 2.96 * s, 0.12 * s, 0.16 * s, 0.08 * s, segs=6)
        # Glowing lantern glass
        add_cyl(bm_glow, lx, y, z + 3.16 * s, 0.13 * s, 0.16 * s, 0.32 * s, segs=6)


def add_gable_roof(bm, cx, cy, z_base, width, length, peak_h, overhang=0.45, thickness=0.22):
    """Pitched European Gothic roof with graceful eaves overhang."""
    hw = width * 0.5 + overhang
    hl = length * 0.5 + overhang
    slope_len = math.hypot(hw, peak_h)
    ang = math.atan2(peak_h, hw)
    for side in (-1, 1):
        mx = cx + side * hw * 0.5
        mz = z_base + peak_h * 0.5
        add_box(bm, mx, cy, mz, slope_len + 0.12, hl * 2.0, thickness, rot=(0, side * ang, 0))
    # Ridge beam
    add_box(bm, cx, cy, z_base + peak_h + 0.04, 0.22, hl * 2.04, 0.22)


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
    print(f"EXPORTED {out_path.name}: {out_path.stat().st_size / 1024:.1f} KB")


# --------------------------------------------------------------------------- 1. STONE ARCH BRIDGE
def build_stone_arch_bridge():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_cobble = bmesh.new()
    bm_iron = bmesh.new()
    bm_glow = bmesh.new()
    bm_gold = bmesh.new()

    span = 16.0
    width = 4.6
    arch_rise = 1.65
    segs = 20

    def deck_z(x):
        u = x / (span * 0.5)
        return max(0.0, arch_rise * (1.0 - u * u))

    # Curved cobblestone bridge deck + stone underside arch
    for i in range(segs):
        x0 = -span * 0.5 + span * (i / segs)
        x1 = -span * 0.5 + span * ((i + 1) / segs)
        xm = 0.5 * (x0 + x1)
        z0, z1 = deck_z(x0), deck_z(x1)
        zm = 0.5 * (z0 + z1)
        ang = math.atan2(z1 - z0, x1 - x0)
        seg_l = math.hypot(x1 - x0, z1 - z0) * 1.06
        # Roadway slab
        add_box(bm_cobble, xm, 0.0, zm, seg_l, width - 0.5, 0.24, rot=(0, -ang, 0))
        # Structural stone arch ribs & spandrel sides
        for side in (-1, 1):
            add_box(bm_stone, xm, side * (width * 0.5 - 0.16), zm - 0.22, seg_l, 0.36, 0.55, rot=(0, -ang, 0))
            # Low stone curb
            add_box(bm_dark, xm, side * (width * 0.5 - 0.16), zm + 0.24, seg_l, 0.34, 0.32, rot=(0, -ang, 0))
            # Top handrail & wrought-iron vertical balusters
            add_box(bm_iron, xm, side * (width * 0.5 - 0.16), zm + 1.02, seg_l, 0.08, 0.07, rot=(0, -ang, 0))
            add_box(bm_iron, xm, side * (width * 0.5 - 0.16), zm + 0.65, seg_l, 0.05, 0.05, rot=(0, -ang, 0))
            add_cyl(bm_iron, xm, side * (width * 0.5 - 0.16), zm + 0.68, 0.025, 0.025, 0.72, segs=6)

    # 6 sculpted stone abutment & mid-span piers with Gothic caps
    for px in (-7.8, -3.2, 3.2, 7.8):
        pz = deck_z(px)
        for side in (-1, 1):
            py = side * (width * 0.5 - 0.12)
            # Pier column down into water
            add_box(bm_stone, px, py, pz * 0.5 - 0.9, 0.72, 0.72, pz + 2.4)
            add_box(bm_dark, px, py, pz + 0.65, 0.64, 0.64, 1.15)
            add_box(bm_stone, px, py, pz + 1.28, 0.78, 0.78, 0.16)
            # Decorative finial or double streetlamp on the 4 inner/outer piers
            if abs(px) < 4.5:
                add_double_streetlamp(bm_iron, bm_glow, bm_gold, px, py, pz + 1.36, scale=0.88)
            else:
                add_cyl(bm_gold, px, py, pz + 1.52, 0.18, 0.04, 0.34, segs=8)
                add_sphere(bm_glow, px, py, pz + 1.58, 0.13, segs=10, rings=6)

    finish_mesh(bm_stone, "bridge_stone", M["stone"])
    finish_mesh(bm_dark, "bridge_trim", M["stone_dark"])
    finish_mesh(bm_cobble, "bridge_deck", M["cobble"], uv_scale=0.45)
    finish_mesh(bm_iron, "bridge_iron", M["iron"])
    finish_mesh(bm_glow, "bridge_lamps_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_gold, "bridge_gold", M["gold"], smooth=True)
    export_glb("stone_arch_bridge.glb")


# --------------------------------------------------------------------------- 2. GLASS ATELIER CATHEDRAL (★ 玻璃画室)
def build_glass_atelier_cathedral():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_roof = bmesh.new()
    bm_iron = bmesh.new()
    bm_gold = bmesh.new()
    bm_glass_whale = bmesh.new()
    bm_glass_clear = bmesh.new()
    bm_warm = bmesh.new()
    bm_cyan = bmesh.new()

    # Raised stepped Gothic stone plinth
    add_box(bm_dark, 0, 0, 0.35, 13.6, 17.6, 0.70)
    add_box(bm_stone, 0, -9.2, 0.16, 4.8, 1.4, 0.32)
    add_box(bm_stone, 0, -8.5, 0.42, 4.4, 1.0, 0.30)

    # Main Gothic Nave walls
    add_box(bm_stone, 0, 0, 4.6, 11.2, 15.2, 8.2)
    # Recessed front porch facade
    add_box(bm_stone, 0, -7.8, 5.2, 11.8, 1.2, 9.4)
    # Steeply pitched Gothic slate roof over nave
    add_gable_roof(bm_roof, 0, 0, 8.6, 11.6, 15.6, 4.8, overhang=0.55, thickness=0.28)
    # Decorative ridge cresting in gold/iron
    for y in range(-7, 8, 2):
        add_cyl(bm_gold, 0, y, 13.7, 0.08, 0.02, 0.65, segs=6)

    # 8 Flying/stepped Gothic buttresses along both sides
    for side in (-1, 1):
        for y in (-6.2, -2.0, 2.2, 6.2):
            add_box(bm_stone, side * 6.1, y, 3.6, 1.1, 0.95, 6.6)
            add_box(bm_dark, side * 6.3, y, 1.5, 1.35, 1.15, 2.4)
            # Spire pinnacle atop each buttress
            add_cyl(bm_stone, side * 6.1, y, 7.6, 0.42, 0.04, 1.6, segs=4, rot=(0, 0, math.pi / 4))
            add_sphere(bm_gold, side * 6.1, y, 8.45, 0.10)

    # Twin Front Gothic Lancet Towers flanking the rose window
    for side in (-1, 1):
        tx = side * 5.1
        ty = -7.2
        add_box(bm_stone, tx, ty, 6.8, 2.6, 2.6, 13.0)
        add_box(bm_dark, tx, ty, 13.4, 2.9, 2.9, 0.45)
        # Tapered octagonal spire
        add_cyl(bm_roof, tx, ty, 16.5, 1.45, 0.06, 5.8, segs=8)
        add_cyl(bm_gold, tx, ty, 19.7, 0.08, 0.02, 0.9, segs=6)
        # Tall glowing side tower lancet windows
        add_pointed_arch_frame(bm_dark, tx, ty - 1.32, 6.2, 1.1, 3.4, 0.30, thickness=0.16)
        add_pointed_window_pane(bm_warm, tx, ty - 1.36, 6.2, 1.05, 3.35)

    # Central Grand Gothic Portal (front -Y) with carved wooden double doors & warm golden transom light!
    add_pointed_arch_frame(bm_dark, 0, -8.45, 0.7, 3.2, 4.6, 0.55, thickness=0.34)
    add_pointed_arch_frame(bm_gold, 0, -8.52, 0.7, 2.8, 4.2, 0.25, thickness=0.12)
    # Recessed rich dark oak double doors + Gothic arched glowing upper stained-glass tympanum
    bm_door = bmesh.new()
    add_box(bm_door, 0, -8.34, 2.15, 2.65, 0.18, 2.85)
    add_box(bm_gold, 0, -8.45, 2.15, 0.08, 0.10, 2.85)
    add_sphere(bm_gold, -0.26, -8.48, 1.95, 0.09)
    add_sphere(bm_gold, 0.26, -8.48, 1.95, 0.09)
    finish_mesh(bm_door, "cathedral_oak_doors", M["wood"])
    bm_tymp = bmesh.new()
    add_pointed_window_pane(bm_tymp, 0, -8.42, 3.35, 2.55, 1.55)
    finish_mesh(bm_tymp, "cathedral_portal_tympanum", M["glass_whale"], uv_mode="planar_y")

    # HERO FEATURE: Giant Luminous Deep-Sea Whale Stained-Glass Rose Window on Front Facade!
    # Stone surround sits at y=-8.44 (back to -8.64); glowing Whale Rose disc sits cleanly in front at y=-8.74!
    add_cyl(bm_dark, 0, -8.44, 8.5, 2.62, 2.62, 0.36, segs=28, rot=(math.pi / 2, 0, 0))
    # Hollow golden tracery ring around the perimeter (16 bezel segments so nothing blocks the glass!)
    for i in range(24):
        a = 2 * math.pi * i / 24
        m_bz = Matrix.Translation((math.cos(a) * 2.42, -8.72, 8.5 + math.sin(a) * 2.42)) @ Euler((0, a, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.14, 0.14, 0.68, 1.0))
        bmesh.ops.create_cube(bm_gold, size=1.0, matrix=m_bz)
    # Rose glass disc (clean planar UV, cleanly in front at y=-8.74 so the glowing whale shines unobstructed!)
    bm_rose = bmesh.new()
    bmesh.ops.create_circle(bm_rose, cap_ends=True, radius=2.36, segments=32, matrix=Matrix.Translation((0, -8.74, 8.5)) @ Euler((math.pi / 2, 0, 0), 'XYZ').to_matrix().to_4x4())
    finish_mesh(bm_rose, "cathedral_rose_window", M["glass_whale"], uv_mode="planar_y")

    # Side Gothic Stained-Glass Lancet Windows (4 per side)
    for side in (-1, 1):
        for y in (-4.1, 0.1, 4.2):
            add_pointed_arch_frame(bm_dark, side * 5.65, y, 2.0, 2.1, 5.2, 0.35, thickness=0.22, rot_z=math.pi / 2)
            bm_win = bmesh.new()
            add_pointed_window_pane(bm_win, side * 5.72, y, 2.05, 2.02, 5.1, rot_z=math.pi / 2)
            finish_mesh(bm_win, f"cathedral_side_glass_{side}_{int(y)}", M["glass_whale"], uv_mode="planar_x")

    # Rear Botanical Glass Conservatory Dome (Glass Atelier Greenhouse!)
    dome_y = 6.2
    add_cyl(bm_stone, 0, dome_y, 2.2, 4.4, 4.4, 3.6, segs=12)
    add_sphere(bm_glass_clear, 0, dome_y, 5.6, 4.1, segs=16, rings=10)
    # Iron ribs wrapping the glass dome
    for i in range(8):
        ang = i * math.pi / 4.0
        for j in range(6):
            phi = (j + 0.5) * (math.pi * 0.5 / 6)
            r = 4.18 * math.cos(phi)
            z = 5.6 + 4.18 * math.sin(phi)
            add_box(bm_iron, math.cos(ang) * r, dome_y + math.sin(ang) * r, z, 0.14, 0.14, 0.85, rot=(0, phi, ang))
    # Glowing cyan lantern finial atop glass dome
    add_cyl(bm_gold, 0, dome_y, 10.1, 0.65, 0.45, 0.75, segs=8)
    add_sphere(bm_cyan, 0, dome_y, 10.7, 0.36, segs=12, rings=8)

    # Twin entrance streetlamps
    add_double_streetlamp(bm_iron, bm_warm, bm_gold, -3.2, -9.6, 0.0, scale=0.95)
    add_double_streetlamp(bm_iron, bm_warm, bm_gold, 3.2, -9.6, 0.0, scale=0.95)

    finish_mesh(bm_stone, "cathedral_stone", M["stone"])
    finish_mesh(bm_dark, "cathedral_trim", M["stone_dark"])
    finish_mesh(bm_roof, "cathedral_roof", M["roof"])
    finish_mesh(bm_iron, "cathedral_iron", M["iron"])
    finish_mesh(bm_gold, "cathedral_gold", M["gold"], smooth=True)
    finish_mesh(bm_glass_clear, "cathedral_dome_glass", M["glass_clear"], smooth=True)
    finish_mesh(bm_warm, "cathedral_warm_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_cyan, "cathedral_cyan_glow", M["cyan_glow"], smooth=True)
    export_glb("glass_atelier_cathedral.glb")


# --------------------------------------------------------------------------- 3. STARGAZER CLOCK TOWER (★ 观星钟楼)
def build_stargazer_clocktower():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_roof = bmesh.new()
    bm_gold = bmesh.new()
    bm_iron = bmesh.new()
    bm_warm = bmesh.new()
    bm_cyan = bmesh.new()

    # Plinth + Tapered square Gothic tower shaft
    add_box(bm_dark, 0, 0, 0.5, 7.6, 7.6, 1.0)
    add_box(bm_stone, 0, 0, 6.2, 6.2, 6.2, 11.0)
    add_box(bm_dark, 0, 0, 11.9, 6.8, 6.8, 0.55)
    # Belfry / Clock level
    add_box(bm_stone, 0, 0, 14.8, 5.6, 5.6, 5.4)
    add_box(bm_dark, 0, 0, 17.6, 6.3, 6.3, 0.50)

    # Corner stone pilasters & spire pinnacles
    for sx in (-1, 1):
        for sy in (-1, 1):
            add_box(bm_dark, sx * 3.1, sy * 3.1, 6.0, 0.9, 0.9, 11.4)
            add_cyl(bm_stone, sx * 2.9, sy * 2.9, 18.8, 0.45, 0.05, 2.0, segs=4, rot=(0, 0, math.pi / 4))
            add_sphere(bm_gold, sx * 2.9, sy * 2.9, 19.9, 0.12)

    # Tall pointed Gothic steeple
    add_cyl(bm_roof, 0, 0, 21.8, 3.6, 0.08, 8.2, segs=8)
    add_cyl(bm_gold, 0, 0, 26.5, 0.12, 0.02, 1.8, segs=8)

    # Entrance Gothic Arch Door + Lancet Windows
    add_pointed_arch_frame(bm_dark, 0, -3.22, 0.9, 2.4, 3.8, 0.45, thickness=0.28)
    add_pointed_window_pane(bm_warm, 0, -3.18, 0.95, 2.25, 3.65)
    for ang_deg in (0, 90, 180, 270):
        rad = math.radians(ang_deg)
        ox, oy = math.sin(rad) * 3.16, -math.cos(rad) * 3.16
        add_pointed_arch_frame(bm_dark, ox, oy, 6.5, 1.3, 3.8, 0.28, thickness=0.18, rot_z=rad)
        add_pointed_window_pane(bm_cyan, ox, oy, 6.55, 1.2, 3.7, rot_z=rad)
        # Illuminated astronomical clock face on all 4 sides at z=14.8!
        cx, cy = math.sin(rad) * 2.86, -math.cos(rad) * 2.86
        rot_cf = Euler((math.pi / 2, 0, rad), 'XYZ')
        m_ring = Matrix.Translation((cx, cy, 14.8)) @ rot_cf.to_matrix().to_4x4()
        bmesh.ops.create_cone(bm_gold, cap_ends=True, segments=24, radius1=1.78, radius2=1.78, depth=0.18, matrix=m_ring)
        m_face = Matrix.Translation((cx * 1.03, cy * 1.03, 14.8)) @ rot_cf.to_matrix().to_4x4()
        bmesh.ops.create_cone(bm_warm, cap_ends=True, segments=24, radius1=1.55, radius2=1.55, depth=0.10, matrix=m_face)
        # Clock hands in iron
        m_h = Matrix.Translation((cx * 1.06, cy * 1.06, 15.1)) @ Euler((0, 0, rad), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.12, 0.08, 1.05, 1.0))
        bmesh.ops.create_cube(bm_iron, size=1.0, matrix=m_h)
        m_m = Matrix.Translation((cx * 1.06, cy * 1.06, 14.8)) @ Euler((0, 0.85, rad), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.09, 0.08, 1.35, 1.0))
        bmesh.ops.create_cube(bm_iron, size=1.0, matrix=m_m)

    finish_mesh(bm_stone, "clocktower_stone", M["stone"])
    finish_mesh(bm_dark, "clocktower_trim", M["stone_dark"])
    finish_mesh(bm_roof, "clocktower_roof", M["roof"])
    finish_mesh(bm_gold, "clocktower_gold", M["gold"], smooth=True)
    finish_mesh(bm_iron, "clocktower_iron", M["iron"])
    finish_mesh(bm_warm, "clocktower_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_cyan, "clocktower_cyan", M["cyan_glow"], smooth=True)

    # Separate named floating orbiting astrolabe rings around top spire (animated by Three.js!)
    for r_idx, (rad_r, z_r, tilt) in enumerate([(4.2, 22.8, 0.35), (3.1, 23.6, -0.52)], 1):
        bm_ring = bmesh.new()
        segs_r = 36
        tube = 0.11
        for i in range(segs_r):
            a0 = 2 * math.pi * i / segs_r
            a1 = 2 * math.pi * (i + 1) / segs_r
            am = 0.5 * (a0 + a1)
            seg_l = 2 * math.pi * rad_r / segs_r * 1.08
            m = Matrix.Translation((math.cos(am) * rad_r, math.sin(am) * rad_r, 0)) @ Euler((0, 0, am), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((tube, seg_l, tube, 1.0))
            bmesh.ops.create_cube(bm_ring, size=1.0, matrix=m)
        obj_r = finish_mesh(bm_ring, f"astrolabe_ring_{r_idx}", M["cyan_glow" if r_idx == 1 else "gold"])
        obj_r.location = (0, 0, z_r)
        obj_r.rotation_euler = (tilt, 0.2 * r_idx, 0)

    export_glb("stargazer_clocktower.glb")


# --------------------------------------------------------------------------- 4. COZY WHALE COTTAGE (★ 鱼鱼温馨小屋)
def build_cozy_whale_cottage():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_plaster = bmesh.new()
    bm_roof = bmesh.new()
    bm_wood = bmesh.new()
    bm_warm = bmesh.new()
    bm_iron = bmesh.new()
    bm_gold = bmesh.new()

    # Stone foundation & half-timbered upper cottage walls
    add_box(bm_stone, 0, 0, 0.85, 7.6, 6.4, 1.7)
    add_box(bm_plaster, 0, 0, 3.0, 7.2, 6.0, 2.8)
    # Cozy timber half-framing beams
    for sx in (-3.62, -1.8, 0.0, 1.8, 3.62):
        add_box(bm_wood, sx, -3.02, 3.0, 0.18, 0.16, 2.85)
        add_box(bm_wood, sx, 3.02, 3.0, 0.18, 0.16, 2.85)
    for sy in (-3.02, 0.0, 3.02):
        add_box(bm_wood, -3.62, sy, 3.0, 0.16, 0.18, 2.85)
        add_box(bm_wood, 3.62, sy, 3.0, 0.16, 0.18, 2.85)
    add_box(bm_wood, 0, 0, 1.72, 7.45, 6.25, 0.22)
    add_box(bm_wood, 0, 0, 4.35, 7.45, 6.25, 0.22)

    # Steep fairy-tale slate roof + front gable dormer
    add_gable_roof(bm_roof, 0, 0, 4.3, 7.6, 6.4, 3.6, overhang=0.65, thickness=0.26)
    # Dormer projection
    add_box(bm_plaster, 0, -2.5, 5.5, 2.4, 2.2, 1.8)
    add_gable_roof(bm_roof, 0, -2.5, 6.3, 2.6, 2.4, 1.25, overhang=0.28, thickness=0.18)
    # Glowing attic dormer window
    add_box(bm_warm, 0, -3.62, 5.5, 1.35, 0.12, 1.15)
    add_box(bm_wood, 0, -3.68, 5.5, 1.5, 0.08, 0.10)
    add_box(bm_wood, 0, -3.68, 5.5, 0.10, 0.08, 1.25)

    # Cozy stone chimney on right roof
    add_box(bm_stone, 2.4, 1.2, 6.5, 1.1, 1.1, 4.6)
    add_box(bm_stone, 2.4, 1.2, 8.9, 1.32, 1.32, 0.25)

    # Front porch roof + wooden posts + warm arched door
    add_box(bm_stone, 0, -3.8, 0.25, 3.4, 1.8, 0.50)
    for sx in (-1.45, 1.45):
        add_box(bm_wood, sx, -4.4, 1.65, 0.18, 0.18, 2.4)
    add_gable_roof(bm_roof, 0, -3.9, 2.85, 3.4, 1.7, 0.95, overhang=0.22, thickness=0.16)
    add_pointed_arch_frame(bm_wood, 0, -3.12, 0.5, 1.55, 2.45, 0.28, thickness=0.18)
    add_pointed_window_pane(bm_warm, 0, -3.08, 0.55, 1.45, 2.35)

    # Glowing bay windows with wooden mullions & flower boxes
    for wx in (-2.25, 2.25):
        add_box(bm_warm, wx, -3.08, 2.85, 1.35, 0.12, 1.35)
        add_box(bm_wood, wx, -3.15, 2.85, 1.50, 0.10, 0.10)
        add_box(bm_wood, wx, -3.15, 2.85, 0.10, 0.10, 1.45)
        add_box(bm_wood, wx, -3.22, 2.05, 1.55, 0.34, 0.26)
    for sy in (-1.2, 1.2):
        for side in (-1, 1):
            add_box(bm_warm, side * 3.65, sy, 2.85, 0.12, 1.25, 1.35)
            add_box(bm_wood, side * 3.70, sy, 2.85, 0.10, 1.40, 0.10)
            add_box(bm_wood, side * 3.70, sy, 2.85, 0.10, 0.10, 1.45)

    # Porch hanging lantern
    add_cyl(bm_iron, 1.45, -4.4, 2.65, 0.05, 0.05, 0.25, segs=6)
    add_sphere(bm_warm, 1.45, -4.4, 2.42, 0.16)

    finish_mesh(bm_stone, "cottage_stone", M["stone"])
    finish_mesh(bm_plaster, "cottage_plaster", M["plaster"])
    finish_mesh(bm_roof, "cottage_roof", M["roof"])
    finish_mesh(bm_wood, "cottage_wood", M["wood"])
    finish_mesh(bm_warm, "cottage_warm_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_iron, "cottage_iron", M["iron"])
    finish_mesh(bm_gold, "cottage_gold", M["gold"])
    export_glb("cozy_whale_cottage.glb")


# --------------------------------------------------------------------------- 5. CLIFFSIDE LIGHTHOUSE & SEASIDE GAZEBO (★ 悬崖灯塔)
def build_cliff_lighthouse():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_roof = bmesh.new()
    bm_iron = bmesh.new()
    bm_gold = bmesh.new()
    bm_glass = bmesh.new()
    bm_warm = bmesh.new()
    bm_cyan = bmesh.new()

    # Tapered octagonal lighthouse tower
    add_cyl(bm_dark, 0, 0, 0.8, 3.6, 3.3, 1.6, segs=8)
    add_cyl(bm_stone, 0, 0, 7.6, 3.1, 2.1, 12.2, segs=8)
    # Stone gallery corbel & walkway
    add_cyl(bm_dark, 0, 0, 13.9, 2.2, 2.85, 0.75, segs=12)
    add_cyl(bm_stone, 0, 0, 14.4, 2.9, 2.9, 0.28, segs=12)
    # Iron gallery railing
    for i in range(16):
        a = 2 * math.pi * i / 16
        add_cyl(bm_iron, math.cos(a) * 2.72, math.sin(a) * 2.72, 15.05, 0.035, 0.035, 1.05, segs=6)
    # Top iron handrail ring
    for i in range(16):
        a0, a1 = 2 * math.pi * i / 16, 2 * math.pi * (i + 1) / 16
        am = 0.5 * (a0 + a1)
        m = Matrix.Translation((math.cos(am) * 2.72, math.sin(am) * 2.72, 15.55)) @ Euler((0, 0, am), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.07, 1.15, 0.07, 1.0))
        bmesh.ops.create_cube(bm_iron, size=1.0, matrix=m)

    # Glass lantern room + pointed copper/slate dome roof
    add_cyl(bm_glass, 0, 0, 15.8, 1.85, 1.85, 2.5, segs=12)
    for i in range(8):
        a = 2 * math.pi * i / 8
        add_box(bm_iron, math.cos(a) * 1.88, math.sin(a) * 1.88, 15.8, 0.10, 0.10, 2.6)
    add_cyl(bm_roof, 0, 0, 18.2, 2.15, 0.08, 2.6, segs=12)
    add_sphere(bm_gold, 0, 0, 19.65, 0.24)

    # Spiral windows & entrance arch
    add_pointed_arch_frame(bm_dark, 0, -2.95, 1.2, 1.6, 2.6, 0.45, thickness=0.22)
    add_pointed_window_pane(bm_warm, 0, -2.92, 1.25, 1.5, 2.5)
    for wz, wang in ((5.5, 0.6), (8.5, -0.7), (11.5, 0.2)):
        r = 2.75 - (wz - 4.0) * 0.07
        add_box(bm_warm, math.sin(wang) * r, -math.cos(wang) * r, wz, 0.65, 0.25, 1.1, rot=(0, 0, wang))

    # Romantic Seaside Wrought-Iron Gazebo right beside the lighthouse (x = -7.2, y = -2.2)
    gx, gy = -7.2, -2.2
    add_cyl(bm_stone, gx, gy, 0.22, 3.1, 3.2, 0.44, segs=8)
    for i in range(8):
        a = 2 * math.pi * i / 8
        add_cyl(bm_iron, gx + math.cos(a) * 2.65, gy + math.sin(a) * 2.65, 2.05, 0.08, 0.07, 3.25, segs=8)
    add_cyl(bm_roof, gx, gy, 4.35, 3.2, 0.12, 1.6, segs=8)
    add_sphere(bm_cyan, gx, gy, 3.35, 0.28)  # hanging starlight orb inside gazebo

    finish_mesh(bm_stone, "lighthouse_stone", M["stone"])
    finish_mesh(bm_dark, "lighthouse_trim", M["stone_dark"])
    finish_mesh(bm_roof, "lighthouse_roof", M["roof"])
    finish_mesh(bm_iron, "lighthouse_iron", M["iron"])
    finish_mesh(bm_gold, "lighthouse_gold", M["gold"], smooth=True)
    finish_mesh(bm_glass, "lighthouse_glass", M["glass_clear"], smooth=True)
    finish_mesh(bm_warm, "lighthouse_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_cyan, "gazebo_orb", M["cyan_glow"], smooth=True)

    # Separate named spinning Fresnel beacon core (rotated by Three.js!)
    bm_b = bmesh.new()
    add_cyl(bm_b, 0, 0, 0, 0.72, 0.72, 1.25, segs=12)
    obj_b = finish_mesh(bm_b, "lighthouse_beacon", M["warm_glow"], smooth=True)
    obj_b.location = (0, 0, 15.8)

    export_glb("cliff_lighthouse.glb")


if __name__ == "__main__":
    build_stone_arch_bridge()
    build_glass_atelier_cathedral()
    build_stargazer_clocktower()
    build_cozy_whale_cottage()
    build_cliff_lighthouse()
    print("FORGE_PART_A_DONE")
