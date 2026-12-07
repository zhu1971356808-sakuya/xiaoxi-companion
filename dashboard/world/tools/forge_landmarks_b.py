#!/usr/bin/env python3
"""
Headless Blender 5.3 Architectural Asset Forge — Part B
Builds remaining 4 exterior landmarks + street props & sculpted organic tree trunks + 3 enterable interiors:
  6. neon_arcade_pavilion.glb   (霓虹电玩亭 + 实时 MuMu 投屏大幕)
  7. waterwheel_mill.glb        (以太水车磨坊 + 动态水车 + 蓝晶石炉)
  8. harbor_cafe_post.glb       (海湾放映咖啡馆 & QQ空间红木邮局)
  9. props_and_trees.glb        (双头街灯、石灯笼、铁艺栏杆、木长椅、星盘台 + 3款雕塑感扭曲树干)
 10. interior_atelier.glb       (★ 玻璃画室内殿 + 彩窗 + 吊灯 + 3座真画作画架)
 11. interior_cottage.glb       (★ 鱼鱼温馨小屋室内 + 床 + 书桌 + 大盆白饭彩蛋)
 12. interior_clocktower.glb    (★ 观星钟楼记忆图书馆 + 星环书架 + 记忆光球)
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
        "stone": make_mat("mat_stone", (0.76, 0.77, 0.84), rough=0.78),
        "stone_dark": make_mat("mat_stone_dark", (0.45, 0.47, 0.56), rough=0.82),
        "cobble": make_mat("mat_cobble", (0.62, 0.64, 0.72), rough=0.68),
        "roof": make_mat("mat_roof", (0.26, 0.28, 0.44), rough=0.58),
        "wood": make_mat("mat_wood", (0.38, 0.24, 0.16), rough=0.72),
        "bark": make_mat("mat_bark", (0.24, 0.18, 0.16), rough=0.88),
        "plaster": make_mat("mat_plaster", (0.90, 0.87, 0.82), rough=0.82),
        "iron": make_mat("mat_iron", (0.14, 0.16, 0.22), rough=0.35, metal=0.82),
        "gold": make_mat("mat_gold", (0.88, 0.72, 0.34), rough=0.28, metal=0.88),
        "red_post": make_mat("mat_red_post", (0.72, 0.18, 0.22), rough=0.45, metal=0.25),
        "fabric_blue": make_mat("mat_fabric_blue", (0.28, 0.52, 0.86), rough=0.86),
        "fabric_white": make_mat("mat_fabric_white", (0.95, 0.96, 0.98), rough=0.78),
        "banner": make_mat("mat_banner", (0.58, 0.16, 0.28), rough=0.85),
        "glass_whale": make_mat("mat_glass_whale", (0.35, 0.72, 0.95), rough=0.18, emit_color=(0.35, 0.76, 1.0), emit_strength=2.2),
        "warm_glow": make_mat("mat_warm_glow", (1.0, 0.86, 0.56), rough=0.15, emit_color=(1.0, 0.78, 0.38), emit_strength=3.6),
        "cyan_glow": make_mat("mat_cyan_glow", (0.45, 0.92, 1.0), rough=0.15, emit_color=(0.28, 0.88, 1.0), emit_strength=3.2),
        "pink_glow": make_mat("mat_pink_glow", (1.0, 0.42, 0.78), rough=0.15, emit_color=(1.0, 0.35, 0.72), emit_strength=2.8),
        "glass_clear": make_mat("mat_glass_clear", (0.68, 0.84, 0.96), rough=0.12, metal=0.12),
        "arcade_screen": make_mat("mat_arcade_screen", (0.18, 0.25, 0.38), rough=0.15, emit_color=(0.32, 0.55, 0.88), emit_strength=1.4),
        "cinema_screen": make_mat("mat_cinema_screen", (0.22, 0.24, 0.36), rough=0.25, emit_color=(0.45, 0.52, 0.75), emit_strength=1.2),
        "easel_1": make_mat("mat_easel_1", (0.88, 0.90, 0.95), rough=0.45, emit_color=(0.25, 0.30, 0.40), emit_strength=0.45),
        "easel_2": make_mat("mat_easel_2", (0.88, 0.90, 0.95), rough=0.45, emit_color=(0.25, 0.30, 0.40), emit_strength=0.45),
        "easel_3": make_mat("mat_easel_3", (0.88, 0.90, 0.95), rough=0.45, emit_color=(0.25, 0.30, 0.40), emit_strength=0.45),
    }


def apply_box_uv(bm, scale=0.35):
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


def finish_mesh(bm, name, mat, uv_mode="box", uv_scale=0.35, smooth=False):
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


def add_quad_screen(cx, cy, cz, w, h, mat, name, rot_z=0.0):
    """Single crisp forward-facing quad with exact 0..1 UVs for live dynamic canvases."""
    bm = bmesh.new()
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    hw, hh = w * 0.5, h * 0.5
    v0 = bm.verts.new(rot_m @ Vector((-hw, 0, -hh)))
    v1 = bm.verts.new(rot_m @ Vector((hw, 0, -hh)))
    v2 = bm.verts.new(rot_m @ Vector((hw, 0, hh)))
    v3 = bm.verts.new(rot_m @ Vector((-hw, 0, hh)))
    face = bm.faces.new([v0, v1, v2, v3])
    uv_layer = bm.loops.layers.uv.verify()
    uvs = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for loop, uv in zip(face.loops, uvs):
        loop[uv_layer].uv = uv
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def add_gable_roof(bm, cx, cy, z_base, width, length, peak_h, overhang=0.45, thickness=0.22):
    hw = width * 0.5 + overhang
    hl = length * 0.5 + overhang
    slope_len = math.hypot(hw, peak_h)
    ang = math.atan2(peak_h, hw)
    for side in (-1, 1):
        add_box(bm, cx + side * hw * 0.5, cy, z_base + peak_h * 0.5, slope_len + 0.12, hl * 2.0, thickness, rot=(0, side * ang, 0))
    add_box(bm, cx, cy, z_base + peak_h + 0.04, 0.20, hl * 2.04, 0.20)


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


# --------------------------------------------------------------------------- 6. NEON ARCADE PAVILION (霓虹电玩亭)
def build_neon_arcade_pavilion():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_iron = bmesh.new()
    bm_roof = bmesh.new()
    bm_cyan = bmesh.new()
    bm_pink = bmesh.new()
    bm_gold = bmesh.new()

    # Octagonal Gothic-Cyber kiosk base
    add_cyl(bm_stone, 0, 0, 0.28, 3.6, 3.4, 0.56, segs=8)
    for i in range(6):
        a = 2 * math.pi * i / 6
        add_cyl(bm_iron, math.cos(a) * 2.85, math.sin(a) * 2.85, 2.3, 0.11, 0.09, 3.6, segs=8)
    # Ornate pagoda-gothic curved roof
    add_cyl(bm_roof, 0, 0, 4.9, 3.9, 1.3, 1.8, segs=8)
    add_cyl(bm_roof, 0, 0, 6.2, 1.35, 0.08, 1.3, segs=8)
    add_sphere(bm_cyan, 0, 0, 7.05, 0.24)
    # Glowing cyan & pink neon accent rings around eaves
    for i in range(16):
        a = 2 * math.pi * i / 16
        add_box(bm_cyan, math.cos(a) * 3.55, math.sin(a) * 3.55, 4.05, 0.95, 0.09, 0.09, rot=(0, 0, a + math.pi / 2))
        add_box(bm_pink, math.cos(a) * 1.45, math.sin(a) * 1.45, 5.75, 0.45, 0.07, 0.07, rot=(0, 0, a + math.pi / 2))

    # Central portrait Phone/Arcade showcase cabinet (9:16 vertical screen facing -Y!)
    add_box(bm_iron, 0, 0.35, 2.15, 2.25, 0.85, 3.55)
    add_box(bm_gold, 0, -0.05, 2.25, 1.98, 0.14, 3.15)
    # Arcade joystick / control desk ledge
    add_box(bm_stone, 0, -0.52, 1.05, 2.15, 0.72, 0.22)
    add_sphere(bm_pink, -0.45, -0.62, 1.28, 0.09)
    add_sphere(bm_cyan, 0.35, -0.62, 1.22, 0.07)
    add_sphere(bm_cyan, 0.58, -0.62, 1.22, 0.07)

    finish_mesh(bm_stone, "arcade_stone", M["stone"])
    finish_mesh(bm_iron, "arcade_iron", M["iron"])
    finish_mesh(bm_roof, "arcade_roof", M["roof"])
    finish_mesh(bm_cyan, "arcade_cyan_neon", M["cyan_glow"], smooth=True)
    finish_mesh(bm_pink, "arcade_pink_neon", M["pink_glow"], smooth=True)
    finish_mesh(bm_gold, "arcade_gold", M["gold"])

    # Live dynamic portrait screen quad (1.76 x 3.00 -> ~9:16 aspect ratio for MuMu 12!)
    add_quad_screen(0, -0.14, 2.32, 1.72, 2.96, M["arcade_screen"], "arcade_screen")
    export_glb("neon_arcade_pavilion.glb")


# --------------------------------------------------------------------------- 7. ETHER WATERWHEEL MILL (以太水车磨坊)
def build_waterwheel_mill():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_roof = bmesh.new()
    bm_wood = bmesh.new()
    bm_warm = bmesh.new()
    bm_cyan = bmesh.new()

    # Stone millhouse
    add_box(bm_dark, 0, 0, 0.75, 6.8, 6.2, 1.5)
    add_box(bm_stone, 0, 0, 3.4, 6.2, 5.6, 4.2)
    add_gable_roof(bm_roof, 0, 0, 5.4, 6.6, 6.0, 3.1, overhang=0.55, thickness=0.24)
    # Glowing windows + side axle housing
    add_box(bm_warm, 0, -2.85, 3.2, 1.4, 0.14, 1.6)
    add_box(bm_wood, 0, -2.92, 3.2, 1.55, 0.08, 0.10)
    add_box(bm_wood, 0, -2.92, 3.2, 0.10, 0.08, 1.7)
    # Ether Crystal Reactor Spire on front-right (+X, -Y -> Three.js +X, +Z) facing the bridge!
    add_cyl(bm_dark, 2.7, -2.3, 1.2, 1.15, 0.95, 2.4, segs=6)
    add_cyl(bm_stone, 2.7, -2.3, 4.8, 0.95, 0.75, 0.4, segs=6)

    finish_mesh(bm_stone, "mill_stone", M["stone"])
    finish_mesh(bm_dark, "mill_trim", M["stone_dark"])
    finish_mesh(bm_roof, "mill_roof", M["roof"])
    finish_mesh(bm_wood, "mill_wood", M["wood"])
    finish_mesh(bm_warm, "mill_warm", M["warm_glow"])

    # Separate named animated glowing ether crystal core
    bm_c = bmesh.new()
    add_cyl(bm_c, 0, 0, 0.65, 0.55, 0.04, 1.3, segs=6)
    add_cyl(bm_c, 0, 0, -0.65, 0.04, 0.55, 1.3, segs=6)
    obj_c = finish_mesh(bm_c, "crystal_core", M["cyan_glow"])
    obj_c.location = (2.7, -2.3, 3.4)

    # Separate named animated wooden paddle Waterwheel Rotor on LEFT (-X = west bank dipping straight into the starry brook!)
    bm_w = bmesh.new()
    add_cyl(bm_w, 0, 0, 0, 0.25, 0.25, 1.4, segs=10, rot=(0, math.pi / 2, 0))
    rad_w = 2.45
    for i in range(12):
        a = 2 * math.pi * i / 12
        for sx in (-0.42, 0.42):
            add_box(bm_w, sx, math.cos(a) * rad_w * 0.5, math.sin(a) * rad_w * 0.5, 0.10, rad_w, 0.12, rot=(a, 0, 0))
            add_box(bm_w, sx, math.cos(a) * rad_w, math.sin(a) * rad_w, 0.14, 0.18, 1.32, rot=(a, 0, 0))
        add_box(bm_w, 0, math.cos(a) * (rad_w + 0.12), math.sin(a) * (rad_w + 0.12), 1.05, 0.52, 0.08, rot=(a, 0, 0))
    obj_w = finish_mesh(bm_w, "waterwheel_rotor", M["wood"])
    obj_w.location = (-3.7, 0.0, 2.0)

    export_glb("waterwheel_mill.glb")


# --------------------------------------------------------------------------- 8. HARBOR CINEMA CAFE & POST (海湾咖啡邮局)
def build_harbor_cafe_post():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_plaster = bmesh.new()
    bm_roof = bmesh.new()
    bm_wood = bmesh.new()
    bm_iron = bmesh.new()
    bm_red = bmesh.new()
    bm_gold = bmesh.new()
    bm_warm = bmesh.new()
    bm_aw_b = bmesh.new()
    bm_aw_w = bmesh.new()

    # Cafe terrace & charming facade
    add_box(bm_stone, 0, 0, 0.25, 9.2, 6.8, 0.50)
    add_box(bm_plaster, 0, 1.1, 2.5, 7.6, 4.2, 4.2)
    add_gable_roof(bm_roof, 0, 1.1, 4.5, 7.8, 4.4, 2.4, overhang=0.45, thickness=0.22)
    # Striped cafe awning over terrace
    for i in range(9):
        ax = -3.2 + i * 0.8
        target_bm = bm_aw_b if i % 2 == 0 else bm_aw_w
        add_box(target_bm, ax, -1.85, 3.05, 0.78, 2.1, 0.10, rot=(-0.28, 0, 0))
    # Glowing cafe shop windows
    for wx in (-2.1, 2.1):
        add_box(bm_warm, wx, -1.04, 2.1, 1.8, 0.12, 1.7)
        add_box(bm_wood, wx, -1.10, 2.1, 1.95, 0.08, 0.08)

    # Bistro tables & chairs on terrace
    for tx in (-2.0, 1.8):
        add_cyl(bm_iron, tx, -2.35, 0.85, 0.06, 0.06, 0.85, segs=8)
        add_cyl(bm_wood, tx, -2.35, 1.28, 0.58, 0.58, 0.08, segs=12)
        add_sphere(bm_warm, tx, -2.35, 1.44, 0.11)  # cozy table candle lantern

    # Outdoor Bilibili Cinema Frame on left terrace (16:9 screen)
    add_box(bm_wood, -5.8, -0.5, 2.2, 0.22, 0.22, 4.4)
    add_box(bm_wood, -2.2, -0.5, 2.2, 0.22, 0.22, 4.4)
    add_box(bm_iron, -4.0, -0.5, 2.75, 3.7, 0.25, 2.25)

    # Ornate Red & Gold QQ Space Postbox on right side
    px, py = 5.2, -1.8
    add_cyl(bm_red, px, py, 1.05, 0.36, 0.36, 1.7, segs=12)
    add_sphere(bm_red, px, py, 1.92, 0.37, segs=12, rings=8)
    add_cyl(bm_gold, px, py, 1.92, 0.40, 0.40, 0.09, segs=12)
    add_box(bm_iron, px, py - 0.36, 1.45, 0.36, 0.08, 0.09)

    finish_mesh(bm_stone, "cafe_stone", M["stone"])
    finish_mesh(bm_plaster, "cafe_plaster", M["plaster"])
    finish_mesh(bm_roof, "cafe_roof", M["roof"])
    finish_mesh(bm_wood, "cafe_wood", M["wood"])
    finish_mesh(bm_iron, "cafe_iron", M["iron"])
    finish_mesh(bm_red, "postbox_red", M["red_post"], smooth=True)
    finish_mesh(bm_gold, "postbox_gold", M["gold"], smooth=True)
    finish_mesh(bm_warm, "cafe_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_aw_b, "awning_blue", M["fabric_blue"])
    finish_mesh(bm_aw_w, "awning_white", M["fabric_white"])

    add_quad_screen(-4.0, -0.66, 2.75, 3.38, 1.92, M["cinema_screen"], "cinema_screen")
    export_glb("harbor_cafe_post.glb")


# --------------------------------------------------------------------------- 9. PROPS & SCULPTED ORGANIC TREE TRUNKS
def add_branch_segment(bm, p0: Vector, p1: Vector, r0: float, r1: float, segs=7):
    v = p1 - p0
    L = v.length
    if L < 1e-4:
        return
    mid = (p0 + p1) * 0.5
    q = Vector((0, 0, 1)).rotation_difference(v.normalized())
    m = Matrix.Translation(mid) @ q.to_matrix().to_4x4()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=segs, radius1=r0, radius2=r1, depth=L * 1.08, matrix=m)


def build_props_and_trees():
    reset_scene()
    M = get_materials()

    # 1. Double-headed Victorian streetlamp
    bm_li, bm_lg, bm_ld = bmesh.new(), bmesh.new(), bmesh.new()
    add_cyl(bm_li, 0, 0, 0.30, 0.22, 0.14, 0.60, segs=8)
    add_cyl(bm_li, 0, 0, 1.95, 0.08, 0.055, 2.85, segs=8)
    add_cyl(bm_ld, 0, 0, 3.45, 0.09, 0.02, 0.25, segs=8)
    add_box(bm_li, 0, 0, 3.22, 1.05, 0.06, 0.06)
    for side in (-1, 1):
        lx = side * 0.50
        add_box(bm_li, side * 0.25, 0, 3.06, 0.38, 0.04, 0.04, rot=(0, side * 0.45, 0))
        add_cyl(bm_li, lx, 0, 3.55, 0.20, 0.03, 0.18, segs=6)
        add_cyl(bm_li, lx, 0, 3.12, 0.12, 0.16, 0.08, segs=6)
        add_cyl(bm_lg, lx, 0, 3.32, 0.13, 0.16, 0.34, segs=6)
    finish_mesh(bm_li, "prop_streetlamp_iron", M["iron"])
    finish_mesh(bm_lg, "prop_streetlamp_glow", M["warm_glow"], smooth=True)
    finish_mesh(bm_ld, "prop_streetlamp_gold", M["gold"], smooth=True)

    # 2. Glowing Stone Lantern (石灯笼)
    bm_st, bm_sg = bmesh.new(), bmesh.new()
    add_cyl(bm_st, 0, 0, 0.15, 0.42, 0.36, 0.30, segs=6)
    add_cyl(bm_st, 0, 0, 0.72, 0.16, 0.14, 0.85, segs=6)
    add_cyl(bm_st, 0, 0, 1.22, 0.34, 0.38, 0.16, segs=6)
    add_cyl(bm_sg, 0, 0, 1.50, 0.22, 0.22, 0.40, segs=6)
    add_cyl(bm_st, 0, 0, 1.88, 0.56, 0.08, 0.36, segs=6)
    finish_mesh(bm_st, "prop_stone_lantern_body", M["stone"])
    finish_mesh(bm_sg, "prop_stone_lantern_glow", M["warm_glow"], smooth=True)

    # 3. Park Bench
    bm_bw, bm_bi = bmesh.new(), bmesh.new()
    for sx in (-0.85, 0.85):
        add_box(bm_bi, sx, 0, 0.26, 0.08, 0.55, 0.52)
        add_box(bm_bi, sx, 0.26, 0.68, 0.08, 0.08, 0.58, rot=(0.18, 0, 0))
    for sy in (-0.16, 0.0, 0.16):
        add_box(bm_bw, 0, sy, 0.52, 2.0, 0.13, 0.05)
    for sz in (0.72, 0.90):
        add_box(bm_bw, 0, 0.24 + (sz - 0.72) * 0.18, sz, 2.0, 0.05, 0.13, rot=(0.18, 0, 0))
    finish_mesh(bm_bw, "prop_bench_wood", M["wood"])
    finish_mesh(bm_bi, "prop_bench_iron", M["iron"])

    # 4. Wrought-Iron Gothic Fence Segment (4m wide)
    bm_fi, bm_fs = bmesh.new(), bmesh.new()
    add_box(bm_fs, 0, 0, 0.16, 4.0, 0.28, 0.32)
    add_box(bm_fi, 0, 0, 0.48, 4.0, 0.05, 0.05)
    add_box(bm_fi, 0, 0, 1.22, 4.0, 0.06, 0.06)
    for i in range(13):
        fx = -1.92 + i * 0.32
        add_cyl(bm_fi, fx, 0, 0.86, 0.022, 0.022, 0.96, segs=6)
        add_cyl(bm_fi, fx, 0, 1.40, 0.045, 0.005, 0.14, segs=4)
    finish_mesh(bm_fi, "prop_fence_iron", M["iron"])
    finish_mesh(bm_fs, "prop_fence_stone", M["stone_dark"])

    # 5. Brass Astrolabe Tuning Console (星盘调参台)
    bm_cs, bm_cg, bm_cc = bmesh.new(), bmesh.new(), bmesh.new()
    add_cyl(bm_cs, 0, 0, 0.55, 0.72, 0.48, 1.1, segs=8)
    add_cyl(bm_cg, 0, 0, 1.15, 0.65, 0.65, 0.08, segs=16)
    for tilt in (0.4, -0.7):
        for i in range(20):
            a = 2 * math.pi * i / 20
            m = Matrix.Translation((0, 0, 1.75)) @ Euler((tilt, tilt * 0.5, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Translation((math.cos(a) * 0.62, math.sin(a) * 0.62, 0)) @ Euler((0, 0, a), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.04, 0.22, 0.04, 1.0))
            bmesh.ops.create_cube(bm_cg, size=1.0, matrix=m)
    add_sphere(bm_cc, 0, 0, 1.75, 0.22, segs=12, rings=8)
    finish_mesh(bm_cs, "prop_console_stone", M["stone_dark"])
    finish_mesh(bm_cg, "prop_console_gold", M["gold"], smooth=True)
    finish_mesh(bm_cc, "prop_console_orb", M["cyan_glow"], smooth=True)

    # 6. Sculpted Organic Curved Gothic Tree Trunk with 5 Graceful Spreading Limbs
    bm_t = bmesh.new()
    trunk_pts = [Vector((0, 0, 0)), Vector((0.12, -0.05, 1.2)), Vector((-0.08, 0.10, 2.4)), Vector((0.05, 0.04, 3.6))]
    rads = [0.42, 0.30, 0.23, 0.16]
    for i in range(len(trunk_pts) - 1):
        add_branch_segment(bm_t, trunk_pts[i], trunk_pts[i + 1], rads[i], rads[i + 1], segs=8)
    # Exposed roots
    for i in range(5):
        a = 2 * math.pi * i / 5 + 0.3
        add_branch_segment(bm_t, Vector((0, 0, 0.45)), Vector((math.cos(a) * 0.75, math.sin(a) * 0.75, -0.05)), 0.16, 0.05, segs=6)
    # 5 primary curved boughs tucked richly inside the lush leaf canopy (zero bare sticks poking out!)
    limbs = [
        (trunk_pts[2], Vector((1.15, 0.55, 4.0)), Vector((1.65, 0.85, 4.55))),
        (trunk_pts[2], Vector((-1.10, 0.65, 3.95)), Vector((-1.60, 0.90, 4.50))),
        (trunk_pts[3], Vector((0.35, -1.15, 4.3)), Vector((0.55, -1.65, 4.80))),
        (trunk_pts[3], Vector((-0.95, -0.85, 4.4)), Vector((-1.40, -1.20, 4.95))),
        (trunk_pts[3], Vector((0.15, 0.20, 4.6)), Vector((0.08, 0.12, 5.20))),
    ]
    for p0, p1, p2 in limbs:
        add_branch_segment(bm_t, p0, p1, 0.15, 0.09, segs=6)
        add_branch_segment(bm_t, p1, p2, 0.09, 0.04, segs=5)
    finish_mesh(bm_t, "prop_tree_trunk", M["bark"], smooth=True)

    export_glb("props_and_trees.glb")


# --------------------------------------------------------------------------- 10. INTERIOR A: GLASS ATELIER CATHEDRAL (★ 玻璃画室内殿)
def build_interior_atelier():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_wood = bmesh.new()
    bm_gold = bmesh.new()
    bm_iron = bmesh.new()
    bm_warm = bmesh.new()
    bm_banner = bmesh.new()

    # Cathedral floor & soaring ribbed Gothic nave walls
    add_box(bm_dark, 0, 0, -0.2, 16.0, 22.0, 0.4)
    add_box(bm_stone, 0, 0, 0.04, 5.4, 21.0, 0.08)  # center aisle carpet/stone runner
    for side in (-1, 1):
        add_box(bm_stone, side * 7.8, 0, 5.5, 0.6, 22.0, 11.2)
    add_box(bm_stone, 0, 10.8, 6.0, 16.0, 0.6, 12.2)
    add_box(bm_stone, 0, -10.8, 6.0, 16.0, 0.6, 12.2)
    # Vaulted ceiling roof
    add_gable_roof(bm_dark, 0, 0, 10.6, 16.0, 22.0, 4.2, overhang=0.0, thickness=0.35)

    # 5 pairs of towering stone nave columns + ceiling ribs + crimson banners!
    for y in (-8.0, -4.0, 0.0, 4.0, 8.0):
        for side in (-1, 1):
            add_cyl(bm_stone, side * 6.2, y, 5.2, 0.42, 0.38, 10.4, segs=10)
            add_box(bm_dark, side * 6.2, y, 0.4, 1.1, 1.1, 0.8)
            add_box(bm_gold, side * 6.2, y, 10.2, 0.95, 0.95, 0.35)
            # Hanging crimson-gold banners (just like BV1XP1MzrEDr's ★ 教堂内殿!)
            add_box(bm_banner, side * 5.45, y, 6.4, 0.06, 0.95, 3.6)
            add_box(bm_gold, side * 5.45, y, 8.25, 0.12, 1.15, 0.12)
        # Overhead gothic vault arch rib
        for s in (-1, 1):
            add_box(bm_dark, s * 3.2, y, 12.1, 6.8, 0.35, 0.38, rot=(0, s * 0.42, 0))

    # 2 Grand Hanging Wrought-Iron Candle Chandeliers
    for cy in (-3.0, 4.2):
        add_cyl(bm_iron, 0, cy, 10.8, 0.05, 0.05, 5.5, segs=6)
        for i in range(12):
            a = 2 * math.pi * i / 12
            rx, ry = math.cos(a) * 1.9, cy + math.sin(a) * 1.9
            add_box(bm_iron, rx, ry, 8.0, 0.12, 1.05, 0.12, rot=(0, 0, a))
            if i % 2 == 0:
                add_cyl(bm_gold, rx, ry, 8.22, 0.08, 0.08, 0.32, segs=6)
                add_sphere(bm_warm, rx, ry, 8.48, 0.16, segs=10, rings=6)

    # Back Wall Giant Glowing Whale Rose Window + Tall Stained-Glass Lancets
    bm_rose = bmesh.new()
    bmesh.ops.create_circle(bm_rose, cap_ends=True, radius=3.4, segments=32, matrix=Matrix.Translation((0, 10.35, 7.6)) @ Euler((math.pi / 2, 0, 0), 'XYZ').to_matrix().to_4x4())
    finish_mesh(bm_rose, "interior_rose_whale", M["glass_whale"], uv_mode="planar_y")
    for side in (-1, 1):
        for wy in (-6.0, -2.0, 2.0, 6.0):
            bm_sw = bmesh.new()
            bmesh.ops.create_grid(bm_sw, x_segments=1, y_segments=1, size=1.0, matrix=Matrix.Translation((side * 7.42, wy, 5.2)) @ Euler((0, math.pi / 2, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((3.2, 1.15, 1.0, 1.0)))
            finish_mesh(bm_sw, f"interior_side_win_{side}_{int(wy)}", M["glass_whale"], uv_mode="planar_x")

    # 3 Wooden Artist Easels arranged in a semi-circle on the altar platform (displaying REAL XiaoXi paintings!)
    add_box(bm_dark, 0, 5.8, 0.22, 9.6, 4.6, 0.44)
    easel_specs = [
        (-3.0, 5.2, 0.24, "easel_1", "easel_canvas_1"),
        (0.0,  6.1, 0.0,  "easel_2", "easel_canvas_2"),
        (3.0,  5.2, -0.24,"easel_3", "easel_canvas_3"),
    ]
    for ex, ey, erot, mat_k, cname in easel_specs:
        rm = Matrix.Translation((ex, ey, 0.44)) @ Euler((0, 0, erot), 'XYZ').to_matrix().to_4x4()
        # Tripod wooden legs + shelf (all positioned cleanly BEHIND the vertical painting canvas!)
        for lx, ly, rx in ((-0.75, 0.16, 0.06), (0.75, 0.16, 0.06), (0.0, 0.85, -0.28)):
            m = rm @ Matrix.Translation((lx, ly, 1.25)) @ Euler((rx, 0, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.09, 0.09, 2.55, 1.0))
            bmesh.ops.create_cube(bm_wood, size=1.0, matrix=m)
        m_sh = rm @ Matrix.Translation((0, -0.10, 1.26)) @ Matrix.Diagonal((2.45, 0.24, 0.10, 1.0))
        bmesh.ops.create_cube(bm_wood, size=1.0, matrix=m_sh)
        # Upright gilded picture frame backing cleanly BEHIND canvas (no tilt mismatch!)
        m_fr = rm @ Matrix.Translation((0, 0.02, 2.15)) @ Matrix.Diagonal((2.32, 0.10, 1.54, 1.0))
        bmesh.ops.create_cube(bm_gold, size=1.0, matrix=m_fr)
        # Crisp unobstructed 16:9-friendly painting canvas quad cleanly 0.14m in FRONT of frame!
        fwd_x = math.sin(erot) * 0.14
        fwd_y = -math.cos(erot) * 0.14
        add_quad_screen(ex + fwd_x, ey + fwd_y, 2.59, 2.12, 1.34, M[mat_k], cname, rot_z=erot)

    finish_mesh(bm_stone, "int_atelier_stone", M["stone"])
    finish_mesh(bm_dark, "int_atelier_dark", M["stone_dark"])
    finish_mesh(bm_wood, "int_atelier_wood", M["wood"])
    finish_mesh(bm_gold, "int_atelier_gold", M["gold"], smooth=True)
    finish_mesh(bm_iron, "int_atelier_iron", M["iron"])
    finish_mesh(bm_warm, "int_atelier_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_banner, "int_atelier_banners", M["banner"])
    export_glb("interior_atelier.glb")


# --------------------------------------------------------------------------- 11. INTERIOR B: COZY WHALE COTTAGE (★ 鱼鱼温馨小屋室内)
def build_interior_cottage():
    reset_scene()
    M = get_materials()
    bm_wood = bmesh.new()
    bm_plaster = bmesh.new()
    bm_blue = bmesh.new()
    bm_white = bmesh.new()
    bm_warm = bmesh.new()
    bm_cyan = bmesh.new()
    bm_iron = bmesh.new()
    bm_gold = bmesh.new()

    # Warm timber room shell with cozy wainscoting & ceiling timber beams
    add_box(bm_wood, 0, 0, -0.15, 10.0, 9.0, 0.3)
    add_box(bm_plaster, 0, 4.4, 2.8, 10.0, 0.3, 5.6)
    add_box(bm_plaster, -4.9, 0, 2.8, 0.3, 9.0, 5.6)
    add_box(bm_plaster, 4.9, 0, 2.8, 0.3, 9.0, 5.6)
    # Cozy timber dado trim & corner posts
    add_box(bm_wood, 0, 4.22, 0.55, 9.6, 0.12, 1.1)
    add_box(bm_wood, -4.72, 0, 0.55, 0.12, 8.8, 1.1)
    add_box(bm_wood, 4.72, 0, 0.55, 0.12, 8.8, 1.1)
    for cx_p in (-4.65, 4.65):
        add_box(bm_wood, cx_p, 4.18, 2.8, 0.26, 0.26, 5.5)
    add_gable_roof(bm_wood, 0, 0, 5.4, 10.0, 9.0, 2.6, overhang=0.0, thickness=0.25)

    # Cozy round deep-sea woven rug under the center tea table!
    add_cyl(bm_blue, 0.4, 0.4, 0.025, 2.15, 2.15, 0.04, segs=24)
    add_cyl(bm_gold, 0.4, 0.4, 0.02, 2.26, 2.26, 0.03, segs=24)

    # Cozy bed with deep-sea blue quilt & plush pillow (left corner)
    add_box(bm_wood, -3.1, 2.2, 0.38, 2.5, 3.2, 0.55)
    add_box(bm_wood, -3.1, 3.75, 1.0, 2.6, 0.16, 1.35)
    add_box(bm_white, -3.1, 2.2, 0.72, 2.35, 3.0, 0.25)
    add_box(bm_blue, -3.1, 1.75, 0.86, 2.40, 2.15, 0.18)
    add_box(bm_white, -3.1, 3.25, 0.96, 1.5, 0.55, 0.22)

    # Wooden desk + glowing lamp + diary book (right back)
    add_box(bm_wood, 2.8, 3.2, 0.95, 2.6, 1.2, 0.12)
    for lx in (1.65, 3.95):
        for ly in (2.7, 3.7):
            add_box(bm_wood, lx, ly, 0.45, 0.12, 0.12, 0.90)
    add_box(bm_blue, 2.4, 3.1, 1.05, 0.65, 0.45, 0.08)  # diary book
    add_cyl(bm_gold, 3.55, 3.35, 1.25, 0.14, 0.08, 0.45, segs=8)
    add_sphere(bm_warm, 3.55, 3.35, 1.58, 0.20)

    # EASTER EGG: Round Tea Table with Giant White Porcelain Rice Bowl ("大盆白饭"!)
    add_cyl(bm_wood, 0.4, 0.4, 0.38, 0.15, 0.15, 0.76, segs=8)
    add_cyl(bm_wood, 0.4, 0.4, 0.78, 1.22, 1.22, 0.10, segs=20)
    # Big deep-sea blue porcelain bowl + fluffy overflowing mound of white rice + wooden chopsticks!
    add_cyl(bm_blue, 0.4, 0.4, 1.06, 0.44, 0.64, 0.42, segs=20)
    add_cyl(bm_gold, 0.4, 0.4, 1.26, 0.65, 0.65, 0.04, segs=20)
    add_sphere(bm_white, 0.4, 0.4, 1.26, 0.56, segs=16, rings=12)
    add_cyl(bm_wood, 0.72, 0.4, 1.68, 0.024, 0.016, 0.98, segs=6, rot=(0.2, 0.45, 0.2))
    add_cyl(bm_wood, 0.80, 0.46, 1.68, 0.024, 0.016, 0.98, segs=6, rot=(0.15, 0.48, 0.35))

    # Glowing Whale Stained-Glass back window sized cleanly INSIDE the wooden mullion frame!
    bm_cwin = bmesh.new()
    bmesh.ops.create_grid(bm_cwin, x_segments=1, y_segments=1, size=0.5, matrix=Matrix.Translation((0.0, 4.20, 3.15)) @ Euler((math.pi / 2, 0, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((2.48, 2.24, 1.0, 1.0)))
    finish_mesh(bm_cwin, "int_cottage_whale_window", M["glass_whale"], uv_mode="planar_y")
    add_box(bm_wood, 0.0, 4.14, 3.15, 2.55, 0.14, 0.12)
    add_box(bm_wood, 0.0, 4.14, 3.15, 0.12, 0.14, 2.35)
    for edge_z in (2.02, 4.28):
        add_box(bm_wood, 0.0, 4.14, edge_z, 2.65, 0.18, 0.14)
    for edge_x in (-1.26, 1.26):
        add_box(bm_wood, edge_x, 4.14, 3.15, 0.14, 0.18, 2.38)
    add_cyl(bm_iron, 0.4, 0.4, 5.4, 0.04, 0.04, 1.9, segs=6)
    add_sphere(bm_warm, 0.4, 0.4, 4.35, 0.24)

    finish_mesh(bm_wood, "int_cottage_wood", M["wood"])
    finish_mesh(bm_plaster, "int_cottage_walls", M["plaster"])
    finish_mesh(bm_blue, "int_cottage_blue", M["fabric_blue"], smooth=True)
    finish_mesh(bm_white, "int_cottage_rice_white", M["fabric_white"], smooth=True)
    finish_mesh(bm_warm, "int_cottage_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_iron, "int_cottage_iron", M["iron"])
    finish_mesh(bm_gold, "int_cottage_gold", M["gold"], smooth=True)
    export_glb("interior_cottage.glb")


# --------------------------------------------------------------------------- 12. INTERIOR C: CLOCKTOWER MEMORY LIBRARY (★ 观星钟楼记忆图书馆)
def build_interior_clocktower():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_wood = bmesh.new()
    bm_gold = bmesh.new()
    bm_warm = bmesh.new()
    bm_books_b = bmesh.new()
    bm_books_r = bmesh.new()
    bm_books_g = bmesh.new()

    # Circular octagonal observatory library floor & walls
    add_cyl(bm_dark, 0, 0, -0.2, 8.8, 8.8, 0.4, segs=12)
    add_cyl(bm_gold, 0, 0, 0.03, 3.8, 3.8, 0.05, segs=24)  # star compass inlay on floor
    add_cyl(bm_dark, 0, 0, 0.045, 3.3, 3.3, 0.04, segs=24)
    add_cyl(bm_gold, 0, 0, 0.055, 1.8, 1.8, 0.04, segs=24)
    for i in range(12):
        a = 2 * math.pi * i / 12
        wx, wy = math.cos(a) * 8.35, math.sin(a) * 8.35
        add_box(bm_stone, wx, wy, 5.5, 0.65, 4.5, 11.2, rot=(0, 0, a))
        # Open wooden bookshelf frame with 5 tiered horizontal shelves & colorful memory books!
        rot_w = Euler((0, 0, a), 'XYZ').to_matrix().to_4x4()
        base_m = Matrix.Translation((math.cos(a) * 7.65, math.sin(a) * 7.65, 0)) @ rot_w
        # Back panel + left/right upright stiles
        bmesh.ops.create_cube(bm_wood, size=1.0, matrix=base_m @ Matrix.Translation((0.26, 0, 3.2)) @ Matrix.Diagonal((0.12, 3.4, 6.2, 1.0)))
        for sy in (-1.65, 0.0, 1.65):
            bmesh.ops.create_cube(bm_wood, size=1.0, matrix=base_m @ Matrix.Translation((-0.05, sy, 3.2)) @ Matrix.Diagonal((0.58, 0.14, 6.2, 1.0)))
        # 6 horizontal shelves + packed multi-colored hardcover book spines!
        for shelf_i, sz in enumerate((0.45, 1.45, 2.45, 3.45, 4.45, 5.45, 6.25)):
            bmesh.ops.create_cube(bm_wood, size=1.0, matrix=base_m @ Matrix.Translation((-0.05, 0, sz)) @ Matrix.Diagonal((0.60, 3.4, 0.10, 1.0)))
            if shelf_i < 6:
                for b_idx in range(11):
                    by = -1.42 + b_idx * 0.285
                    if abs(by) < 0.12:
                        continue
                    bh = 0.58 + ((i + shelf_i + b_idx) % 3) * 0.11
                    target_b = (bm_books_b, bm_books_r, bm_books_g)[(i + shelf_i * 2 + b_idx) % 3]
                    bmesh.ops.create_cube(target_b, size=1.0, matrix=base_m @ Matrix.Translation((-0.08, by, sz + 0.06 + bh * 0.5)) @ Matrix.Diagonal((0.42, 0.21, bh, 1.0)))
        # Brass wall reading sconces between bookcases
        if i % 2 == 0:
            add_cyl(bm_gold, math.cos(a) * 7.15, math.sin(a) * 7.15, 4.6, 0.08, 0.08, 0.45, segs=6)
            add_sphere(bm_warm, math.cos(a) * 7.15, math.sin(a) * 7.15, 4.92, 0.16)
    # Domed observatory ceiling + stained glass oculus ring
    add_cyl(bm_dark, 0, 0, 12.2, 8.6, 1.4, 3.5, segs=12)

    finish_mesh(bm_stone, "int_lib_stone", M["stone"])
    finish_mesh(bm_dark, "int_lib_dark", M["stone_dark"])
    finish_mesh(bm_wood, "int_lib_shelves", M["wood"])
    finish_mesh(bm_gold, "int_lib_gold", M["gold"], smooth=True)
    finish_mesh(bm_warm, "int_lib_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_books_b, "int_lib_books_blue", M["fabric_blue"])
    finish_mesh(bm_books_r, "int_lib_books_crimson", M["banner"])
    finish_mesh(bm_books_g, "int_lib_books_gold", M["plaster"])

    # Center floating sculpted Memory Constellation Orb (moderate crisp glow, never blinding!) + Ornate Rings
    bm_orb = bmesh.new()
    add_sphere(bm_orb, 0, 0, 0, 0.82, segs=22, rings=14)
    obj_o = finish_mesh(bm_orb, "memory_core_orb", M["glass_whale"], smooth=True)
    obj_o.location = (0, 0, 3.35)

    for idx, (rr, tilt) in enumerate([(1.75, 0.45), (2.35, -0.58)], 1):
        bm_r = bmesh.new()
        for i in range(36):
            a = 2 * math.pi * i / 36
            m = Matrix.Translation((math.cos(a) * rr, math.sin(a) * rr, 0)) @ Euler((0, 0, a), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.06, 0.36, 0.06, 1.0))
            bmesh.ops.create_cube(bm_r, size=1.0, matrix=m)
        obj_r = finish_mesh(bm_r, f"lib_ring_{idx}", M["gold" if idx == 1 else "cyan_glow"])
        obj_r.location = (0, 0, 3.35)
        obj_r.rotation_euler = (tilt, 0.3 * idx, 0)

    export_glb("interior_clocktower.glb")


if __name__ == "__main__":
    build_neon_arcade_pavilion()
    build_waterwheel_mill()
    build_harbor_cafe_post()
    build_props_and_trees()
    build_interior_atelier()
    build_interior_cottage()
    build_interior_clocktower()
    print("FORGE_PART_B_DONE")
