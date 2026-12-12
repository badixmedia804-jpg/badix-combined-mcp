#!/usr/bin/env python3
"""badix-blender — headless Blender 3D tools (MCP server, stdio).

Added 2026-12-12 on user order: Blender ke saare tools combined repo mein.
Claude's directory Blender connector is desktop-only and the official
Blender Lab server needs Blender 5.1+; this server instead drives a
headless Blender (blender --background --python) so it works on a
Codespace/VM with no GUI. State lives in .blend files: most tools take
scene_path (an existing .blend), modify it and save it back.

Env:
  BLENDER_BIN   path to blender executable (default: `blender` on PATH,
                else ~/workspace/tools/blender-dl/*/blender if present)
"""
import glob
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("badix-blender")


def _blender_bin():
    env = os.environ.get("BLENDER_BIN")
    if env and os.path.exists(env):
        return env
    found = shutil.which("blender")
    if found:
        return found
    for pat in ("~/workspace/tools/blender-dl/*/blender",
                "/opt/blender*/blender", "/usr/local/blender*/blender"):
        hits = sorted(glob.glob(os.path.expanduser(pat)))
        if hits:
            return hits[-1]
    return None


# Script executed INSIDE Blender. Args arrive as JSON in a temp file whose
# path is in env BADIX_BLENDER_ARGS; result printed as RESULT_JSON:{...}.
RUNNER = r'''
import bpy, json, math, os, sys
args = json.load(open(os.environ["BADIX_BLENDER_ARGS"]))
op = args.pop("_op")
out = {"op": op}

def save(path=None):
    p = path or bpy.data.filepath
    if p:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(p))
        out["saved"] = os.path.abspath(p)

def obj_info(o):
    return {"name": o.name, "type": o.type,
            "location": [round(v, 4) for v in o.location],
            "rotation_deg": [round(math.degrees(v), 2) for v in o.rotation_euler],
            "scale": [round(v, 4) for v in o.scale],
            "dimensions": [round(v, 4) for v in o.dimensions],
            "materials": [m.name for m in o.data.materials] if hasattr(o.data, "materials") else []}

def get_obj(name):
    o = bpy.data.objects.get(name)
    if o is None:
        raise ValueError(f"object not found: {name}; have: {[x.name for x in bpy.data.objects]}")
    return o

def set_color(o, color, metallic=0.0, roughness=0.5, name=None):
    mat = bpy.data.materials.new(name or (o.name + "_mat"))
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*color[:3], 1.0)
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
    if o.data and hasattr(o.data, "materials"):
        if o.data.materials:
            o.data.materials[0] = mat
        else:
            o.data.materials.append(mat)
    return mat.name

def look_at(o, target):
    import mathutils
    d = mathutils.Vector(target) - o.location
    o.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()

if op == "status":
    out.update({"blender_version": bpy.app.version_string,
                "filepath": bpy.data.filepath or None,
                "objects": len(bpy.data.objects)})
elif op == "new_scene":
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    if args.get("ground", True):
        bpy.ops.mesh.primitive_plane_add(size=args.get("ground_size", 20), location=(0, 0, 0))
        g = bpy.context.active_object; g.name = "Ground"
        set_color(g, args.get("ground_color", [0.8, 0.8, 0.8]), roughness=0.9)
    bpy.ops.object.camera_add(location=args.get("camera_location", [7, -7, 5]))
    cam = bpy.context.active_object; cam.name = "Camera"
    look_at(cam, args.get("camera_target", [0, 0, 1]))
    scene.camera = cam
    bpy.ops.object.light_add(type="SUN", location=(5, -5, 10))
    sun = bpy.context.active_object; sun.name = "Sun"
    sun.data.energy = args.get("sun_energy", 3.0)
    sun.rotation_euler = (math.radians(50), 0, math.radians(35))
    world = bpy.data.worlds.new("World"); scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs[0].default_value = (*args.get("world_color", [0.05, 0.07, 0.12])[:3], 1.0)
    bg.inputs[1].default_value = args.get("world_strength", 1.0)
    scene.render.engine = "BLENDER_EEVEE_NEXT" if hasattr(scene, "eevee") else "BLENDER_EEVEE"
    scene.render.resolution_x = args.get("resolution_x", 1920)
    scene.render.resolution_y = args.get("resolution_y", 1080)
    scene.render.fps = args.get("fps", 30)
    scene.frame_start = 1; scene.frame_end = args.get("frame_end", 90)
    save(args["output_path"])
    out["objects"] = [o.name for o in bpy.data.objects]
elif op == "scene_info":
    scene = bpy.context.scene
    out.update({"filepath": bpy.data.filepath, "engine": scene.render.engine,
                "resolution": [scene.render.resolution_x, scene.render.resolution_y],
                "fps": scene.render.fps, "frame_start": scene.frame_start,
                "frame_end": scene.frame_end,
                "camera": scene.camera.name if scene.camera else None,
                "objects": [obj_info(o) for o in bpy.data.objects],
                "materials": [m.name for m in bpy.data.materials]})
elif op == "object_info":
    out["object"] = obj_info(get_obj(args["name"]))
elif op == "add_object":
    kind = args["kind"]; loc = args.get("location", [0, 0, 1])
    size = args.get("size", 2.0)
    if kind == "cube":
        bpy.ops.mesh.primitive_cube_add(size=size, location=loc)
    elif kind == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(radius=size / 2, location=loc)
        bpy.ops.object.shade_smooth()
    elif kind == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(radius=size / 2, depth=args.get("depth", size), location=loc)
    elif kind == "cone":
        bpy.ops.mesh.primitive_cone_add(radius1=size / 2, depth=args.get("depth", size), location=loc)
    elif kind == "plane":
        bpy.ops.mesh.primitive_plane_add(size=size, location=loc)
    elif kind == "torus":
        bpy.ops.mesh.primitive_torus_add(major_radius=size / 2, minor_radius=size / 8, location=loc)
        bpy.ops.object.shade_smooth()
    elif kind == "monkey":
        bpy.ops.mesh.primitive_monkey_add(size=size, location=loc)
    else:
        raise ValueError(f"unknown kind: {kind}")
    o = bpy.context.active_object
    if args.get("name"):
        o.name = args["name"]
    if args.get("rotation_deg"):
        o.rotation_euler = [math.radians(v) for v in args["rotation_deg"]]
    if args.get("scale"):
        o.scale = args["scale"]
    if args.get("color"):
        set_color(o, args["color"], args.get("metallic", 0.0), args.get("roughness", 0.5))
    save(); out["object"] = obj_info(o)
elif op == "add_house":
    # Simple stylised house: walls, pitched roof, door, windows, chimney.
    base = args.get("location", [0, 0, 0]); w = args.get("width", 4.0)
    d = args.get("depth", 3.5); h = args.get("height", 2.6)
    wall_c = args.get("wall_color", [0.92, 0.85, 0.72])
    roof_c = args.get("roof_color", [0.55, 0.18, 0.12])
    parts = []
    def box(name, sx, sy, sz, x, y, z, color):
        bpy.ops.mesh.primitive_cube_add(location=(base[0] + x, base[1] + y, base[2] + z))
        o = bpy.context.active_object; o.name = name; o.dimensions = (sx, sy, sz)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        set_color(o, color, roughness=0.8); parts.append(o.name); return o
    box("HouseWalls", w, d, h, 0, 0, h / 2, wall_c)
    # Roof: rotated box pair forming a gable.
    roof_len = math.hypot(w / 2 + 0.3, h * 0.55)
    ang = math.atan2(h * 0.55, w / 2 + 0.3)
    for s, sgn in (("HouseRoofL", 1), ("HouseRoofR", -1)):
        r = box(s, roof_len, d + 0.6, 0.15, sgn * (w / 4 + 0.05), 0, h + h * 0.27, roof_c)
        r.rotation_euler = (0, sgn * ang, 0)
    box("HouseDoor", 0.8, 0.08, 1.7, 0, -d / 2 - 0.02, 0.85, args.get("door_color", [0.15, 0.25, 0.55]))
    for i, x in enumerate((-w / 4 - 0.4, w / 4 + 0.4)):
        box(f"HouseWindow{i+1}", 0.7, 0.08, 0.7, x, -d / 2 - 0.02, 1.6,
            args.get("window_color", [1.0, 0.85, 0.4]))
    box("HouseChimney", 0.4, 0.4, 1.0, w / 4, 0.4, h + h * 0.45, [0.5, 0.3, 0.25])
    save(); out["parts"] = parts
elif op == "add_text":
    bpy.ops.object.text_add(location=args.get("location", [0, 0, 2]))
    o = bpy.context.active_object
    o.data.body = args["text"]
    o.data.size = args.get("size", 1.0)
    o.data.extrude = args.get("extrude", 0.05)
    o.data.align_x = "CENTER"
    if args.get("name"):
        o.name = args["name"]
    if args.get("rotation_deg"):
        o.rotation_euler = [math.radians(v) for v in args["rotation_deg"]]
    if args.get("color"):
        set_color(o, args["color"], args.get("metallic", 0.0), args.get("roughness", 0.4))
    save(); out["object"] = obj_info(o)
elif op == "transform_object":
    o = get_obj(args["name"])
    if args.get("location") is not None: o.location = args["location"]
    if args.get("rotation_deg") is not None:
        o.rotation_euler = [math.radians(v) for v in args["rotation_deg"]]
    if args.get("scale") is not None: o.scale = args["scale"]
    save(); out["object"] = obj_info(o)
elif op == "delete_object":
    o = get_obj(args["name"]); bpy.data.objects.remove(o, do_unlink=True)
    save(); out["deleted"] = args["name"]
elif op == "duplicate_object":
    o = get_obj(args["name"])
    n = o.copy()
    if o.data: n.data = o.data.copy()
    bpy.context.collection.objects.link(n)
    if args.get("new_name"): n.name = args["new_name"]
    off = args.get("offset", [2, 0, 0])
    n.location = [o.location[i] + off[i] for i in range(3)]
    save(); out["object"] = obj_info(n)
elif op == "set_material":
    o = get_obj(args["name"])
    out["material"] = set_color(o, args["color"], args.get("metallic", 0.0),
                                args.get("roughness", 0.5), args.get("material_name"))
    save()
elif op == "add_light":
    bpy.ops.object.light_add(type=args.get("light_type", "POINT"),
                             location=args.get("location", [0, 0, 5]))
    o = bpy.context.active_object
    if args.get("name"): o.name = args["name"]
    o.data.energy = args.get("energy", 100.0 if o.data.type != "SUN" else 3.0)
    if args.get("color"): o.data.color = args["color"][:3]
    save(); out["object"] = obj_info(o)
elif op == "set_camera":
    scene = bpy.context.scene
    cam = bpy.data.objects.get(args.get("name", "Camera"))
    if cam is None or cam.type != "CAMERA":
        bpy.ops.object.camera_add(location=args.get("location", [7, -7, 5]))
        cam = bpy.context.active_object; cam.name = args.get("name", "Camera")
    if args.get("location"): cam.location = args["location"]
    if args.get("target"): look_at(cam, args["target"])
    if args.get("lens_mm"): cam.data.lens = args["lens_mm"]
    scene.camera = cam
    save(); out["object"] = obj_info(cam)
elif op == "set_world":
    scene = bpy.context.scene
    if not scene.world:
        scene.world = bpy.data.worlds.new("World")
    scene.world.use_nodes = True
    bg = scene.world.node_tree.nodes["Background"]
    if args.get("color"): bg.inputs[0].default_value = (*args["color"][:3], 1.0)
    if args.get("strength") is not None: bg.inputs[1].default_value = args["strength"]
    save(); out["world"] = scene.world.name
elif op == "set_render_settings":
    scene = bpy.context.scene
    if args.get("engine"): scene.render.engine = args["engine"]
    if args.get("resolution_x"): scene.render.resolution_x = args["resolution_x"]
    if args.get("resolution_y"): scene.render.resolution_y = args["resolution_y"]
    if args.get("fps"): scene.render.fps = args["fps"]
    if args.get("frame_start"): scene.frame_start = args["frame_start"]
    if args.get("frame_end"): scene.frame_end = args["frame_end"]
    if args.get("samples") and hasattr(scene, "cycles"):
        scene.cycles.samples = args["samples"]
    save(); out.update({"engine": scene.render.engine,
                        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
                        "fps": scene.render.fps})
elif op in ("render_image", "look"):
    scene = bpy.context.scene
    if args.get("frame"): scene.frame_set(args["frame"])
    if op == "look":
        scene.render.resolution_percentage = args.get("percentage", 50)
    if args.get("resolution_x"): scene.render.resolution_x = args["resolution_x"]
    if args.get("resolution_y"): scene.render.resolution_y = args["resolution_y"]
    if args.get("engine"): scene.render.engine = args["engine"]
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = os.path.abspath(args["output_path"])
    bpy.ops.render.render(write_still=True)
    out.update({"rendered": scene.render.filepath,
                "resolution": [scene.render.resolution_x, scene.render.resolution_y]})
elif op == "render_animation":
    scene = bpy.context.scene
    if args.get("frame_start"): scene.frame_start = args["frame_start"]
    if args.get("frame_end"): scene.frame_end = args["frame_end"]
    if args.get("fps"): scene.render.fps = args["fps"]
    if args.get("resolution_x"): scene.render.resolution_x = args["resolution_x"]
    if args.get("resolution_y"): scene.render.resolution_y = args["resolution_y"]
    scene.render.image_settings.file_format = "FFMPEG"
    scene.render.ffmpeg.format = "MPEG4"
    scene.render.ffmpeg.codec = "H264"
    scene.render.ffmpeg.constant_rate_factor = "MEDIUM"
    scene.render.filepath = os.path.abspath(args["output_path"])
    bpy.ops.render.render(animation=True)
    out.update({"rendered": scene.render.filepath,
                "frames": [scene.frame_start, scene.frame_end], "fps": scene.render.fps})
elif op == "animate_object":
    o = get_obj(args["name"])
    for kf in args["keyframes"]:
        bpy.context.scene.frame_set(kf["frame"])
        if kf.get("location") is not None:
            o.location = kf["location"]; o.keyframe_insert("location")
        if kf.get("rotation_deg") is not None:
            o.rotation_euler = [math.radians(v) for v in kf["rotation_deg"]]
            o.keyframe_insert("rotation_euler")
        if kf.get("scale") is not None:
            o.scale = kf["scale"]; o.keyframe_insert("scale")
    save(); out["keyframes"] = len(args["keyframes"])
elif op == "execute_code":
    g = {"bpy": bpy, "__name__": "__main__"}
    exec(compile(args["code"], "<blender_execute_code>", "exec"), g)
    if args.get("save", True) and bpy.data.filepath:
        save()
    out["executed"] = True
    out["objects"] = [o.name for o in bpy.data.objects]
elif op == "save_copy":
    save(args["output_path"])
elif op == "export_model":
    fmt = args["format"].lower(); path = os.path.abspath(args["output_path"])
    if fmt in ("glb", "gltf"):
        bpy.ops.export_scene.gltf(filepath=path, export_format="GLB" if fmt == "glb" else "GLTF_SEPARATE")
    elif fmt == "obj":
        bpy.ops.wm.obj_export(filepath=path)
    elif fmt == "stl":
        bpy.ops.wm.stl_export(filepath=path)
    elif fmt == "fbx":
        bpy.ops.export_scene.fbx(filepath=path)
    else:
        raise ValueError(f"unknown format: {fmt}")
    out["exported"] = path
elif op == "import_model":
    path = os.path.abspath(args["input_path"]); ext = path.rsplit(".", 1)[-1].lower()
    before = {o.name for o in bpy.data.objects}
    if ext in ("glb", "gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == "obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == "stl":
        bpy.ops.wm.stl_import(filepath=path)
    elif ext == "fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        raise ValueError(f"unknown extension: {ext}")
    save(); out["imported"] = [o.name for o in bpy.data.objects if o.name not in before]
elif op == "import_hdri":
    scene = bpy.context.scene
    if not scene.world:
        scene.world = bpy.data.worlds.new("World")
    scene.world.use_nodes = True
    nt = scene.world.node_tree
    bg = nt.nodes["Background"]
    tex = nt.nodes.new("ShaderNodeTexEnvironment")
    tex.image = bpy.data.images.load(os.path.abspath(args["input_path"]))
    nt.links.new(tex.outputs["Color"], bg.inputs["Color"])
    if args.get("strength") is not None: bg.inputs[1].default_value = args["strength"]
    save(); out["hdri"] = args["input_path"]
else:
    raise ValueError(f"unknown op: {op}")
print("RESULT_JSON:" + json.dumps(out))
'''


def _run_blender(op, scene_path=None, timeout=1800, **kwargs):
    """Run one op inside headless Blender; return parsed result dict."""
    binary = _blender_bin()
    if not binary:
        return {"error": "Blender not found. Install Blender or set BLENDER_BIN. "
                         "On Codespace run: bash scripts/setup-blender.sh"}
    if scene_path and not os.path.exists(scene_path):
        return {"error": f"scene file not found: {scene_path}"}
    with tempfile.TemporaryDirectory() as td:
        args_file = os.path.join(td, "args.json")
        script_file = os.path.join(td, "runner.py")
        with open(args_file, "w") as f:
            json.dump({"_op": op, **kwargs}, f)
        with open(script_file, "w") as f:
            f.write(RUNNER)
        cmd = [binary, "--background"]
        cmd += [os.path.abspath(scene_path)] if scene_path else ["--factory-startup"]
        cmd += ["--python", script_file]
        env = {**os.environ, "BADIX_BLENDER_ARGS": args_file}
        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            return {"error": f"Blender timed out after {timeout}s"}
    for line in p.stdout.splitlines():
        if line.startswith("RESULT_JSON:"):
            result = json.loads(line[len("RESULT_JSON:"):])
            # Attach real file evidence for renders/exports.
            for key in ("rendered", "exported", "saved"):
                path = result.get(key)
                if path and os.path.exists(path):
                    result[key + "_bytes"] = os.path.getsize(path)
            return result
    tail = (p.stdout[-1500:] + "\n" + p.stderr[-1500:]).strip()
    # Eevee needs libEGL; on a bare VM/Codespace it aborts. Fall back to
    # Cycles CPU automatically so renders still succeed (slower, honest).
    if op in ("render_image", "look", "render_animation") and "libEGL" in tail \
            and kwargs.get("engine") != "CYCLES":
        _run_blender("set_render_settings", scene_path, engine="CYCLES", samples=32)
        result = _run_blender(op, scene_path, timeout=timeout,
                              **{**kwargs, "engine": "CYCLES"})
        if "error" not in result:
            result["engine_fallback"] = "Eevee libEGL missing -> Cycles CPU"
        return result
    return {"error": f"Blender op '{op}' failed (exit {p.returncode})", "output_tail": tail}


@mcp.tool()
def blender_status() -> dict:
    """Blender version + availability check (headless)."""
    return _run_blender("status", timeout=300)


@mcp.tool()
def blender_new_scene(output_path: str, ground: bool = True,
                      ground_color: list = None, world_color: list = None,
                      camera_location: list = None, camera_target: list = None,
                      resolution_x: int = 1920, resolution_y: int = 1080,
                      fps: int = 30, frame_end: int = 90) -> dict:
    """Create a new .blend scene with ground plane, camera, sun light and
    world background, saved to output_path. Colours are [r,g,b] 0..1."""
    kw = {"output_path": output_path, "ground": ground,
          "resolution_x": resolution_x, "resolution_y": resolution_y,
          "fps": fps, "frame_end": frame_end}
    for k, v in (("ground_color", ground_color), ("world_color", world_color),
                 ("camera_location", camera_location), ("camera_target", camera_target)):
        if v is not None:
            kw[k] = v
    return _run_blender("new_scene", **kw)


@mcp.tool()
def blender_scene_info(scene_path: str) -> dict:
    """List every object (location/rotation/scale/dimensions/materials),
    render settings and camera of a .blend file."""
    return _run_blender("scene_info", scene_path)


@mcp.tool()
def blender_object_info(scene_path: str, name: str) -> dict:
    """Details of one object in a .blend file."""
    return _run_blender("object_info", scene_path, name=name)


@mcp.tool()
def blender_add_object(scene_path: str, kind: str, name: str = None,
                       location: list = None, size: float = 2.0,
                       depth: float = None, rotation_deg: list = None,
                       scale: list = None, color: list = None,
                       metallic: float = 0.0, roughness: float = 0.5) -> dict:
    """Add a primitive: cube|sphere|cylinder|cone|plane|torus|monkey.
    Colour [r,g,b] 0..1. Saves the .blend."""
    kw = {"kind": kind, "size": size, "metallic": metallic, "roughness": roughness}
    for k, v in (("name", name), ("location", location), ("depth", depth),
                 ("rotation_deg", rotation_deg), ("scale", scale), ("color", color)):
        if v is not None:
            kw[k] = v
    return _run_blender("add_object", scene_path, **kw)


@mcp.tool()
def blender_add_house(scene_path: str, location: list = None, width: float = 4.0,
                      depth: float = 3.5, height: float = 2.6,
                      wall_color: list = None, roof_color: list = None,
                      door_color: list = None, window_color: list = None) -> dict:
    """Add a stylised 3D house (walls, gable roof, door, lit windows,
    chimney) — the model-animation style used in Islamic Shorts."""
    kw = {"width": width, "depth": depth, "height": height}
    for k, v in (("location", location), ("wall_color", wall_color),
                 ("roof_color", roof_color), ("door_color", door_color),
                 ("window_color", window_color)):
        if v is not None:
            kw[k] = v
    return _run_blender("add_house", scene_path, **kw)


@mcp.tool()
def blender_add_text(scene_path: str, text: str, name: str = None,
                     location: list = None, size: float = 1.0,
                     extrude: float = 0.05, rotation_deg: list = None,
                     color: list = None) -> dict:
    """Add a 3D text object."""
    kw = {"text": text, "size": size, "extrude": extrude}
    for k, v in (("name", name), ("location", location),
                 ("rotation_deg", rotation_deg), ("color", color)):
        if v is not None:
            kw[k] = v
    return _run_blender("add_text", scene_path, **kw)


@mcp.tool()
def blender_transform_object(scene_path: str, name: str, location: list = None,
                             rotation_deg: list = None, scale: list = None) -> dict:
    """Move/rotate/scale an object."""
    kw = {"name": name}
    for k, v in (("location", location), ("rotation_deg", rotation_deg), ("scale", scale)):
        if v is not None:
            kw[k] = v
    return _run_blender("transform_object", scene_path, **kw)


@mcp.tool()
def blender_delete_object(scene_path: str, name: str) -> dict:
    """Delete an object from the scene."""
    return _run_blender("delete_object", scene_path, name=name)


@mcp.tool()
def blender_duplicate_object(scene_path: str, name: str, new_name: str = None,
                             offset: list = None) -> dict:
    """Duplicate an object with a position offset."""
    kw = {"name": name}
    if new_name:
        kw["new_name"] = new_name
    if offset is not None:
        kw["offset"] = offset
    return _run_blender("duplicate_object", scene_path, **kw)


@mcp.tool()
def blender_set_material(scene_path: str, name: str, color: list,
                         metallic: float = 0.0, roughness: float = 0.5,
                         material_name: str = None) -> dict:
    """Give an object a Principled BSDF material colour [r,g,b] 0..1."""
    kw = {"name": name, "color": color, "metallic": metallic, "roughness": roughness}
    if material_name:
        kw["material_name"] = material_name
    return _run_blender("set_material", scene_path, **kw)


@mcp.tool()
def blender_add_light(scene_path: str, light_type: str = "POINT", name: str = None,
                      location: list = None, energy: float = None,
                      color: list = None) -> dict:
    """Add a light: POINT|SUN|SPOT|AREA."""
    kw = {"light_type": light_type}
    for k, v in (("name", name), ("location", location), ("energy", energy), ("color", color)):
        if v is not None:
            kw[k] = v
    return _run_blender("add_light", scene_path, **kw)


@mcp.tool()
def blender_set_camera(scene_path: str, location: list = None, target: list = None,
                       lens_mm: float = None, name: str = "Camera") -> dict:
    """Position the camera and aim it at target [x,y,z]."""
    kw = {"name": name}
    for k, v in (("location", location), ("target", target), ("lens_mm", lens_mm)):
        if v is not None:
            kw[k] = v
    return _run_blender("set_camera", scene_path, **kw)


@mcp.tool()
def blender_set_world(scene_path: str, color: list = None,
                      strength: float = None) -> dict:
    """Set world background colour [r,g,b] and strength."""
    kw = {}
    if color is not None:
        kw["color"] = color
    if strength is not None:
        kw["strength"] = strength
    return _run_blender("set_world", scene_path, **kw)


@mcp.tool()
def blender_set_render_settings(scene_path: str, engine: str = None,
                                resolution_x: int = None, resolution_y: int = None,
                                fps: int = None, frame_start: int = None,
                                frame_end: int = None, samples: int = None) -> dict:
    """Render engine (BLENDER_EEVEE_NEXT|CYCLES), resolution, fps, frames."""
    kw = {}
    for k, v in (("engine", engine), ("resolution_x", resolution_x),
                 ("resolution_y", resolution_y), ("fps", fps),
                 ("frame_start", frame_start), ("frame_end", frame_end),
                 ("samples", samples)):
        if v is not None:
            kw[k] = v
    return _run_blender("set_render_settings", scene_path, **kw)


@mcp.tool()
def blender_render_image(scene_path: str, output_path: str, frame: int = None,
                         resolution_x: int = None, resolution_y: int = None,
                         engine: str = None) -> dict:
    """Render one PNG still from the scene camera. Returns real file size."""
    kw = {"output_path": output_path}
    for k, v in (("frame", frame), ("resolution_x", resolution_x),
                 ("resolution_y", resolution_y), ("engine", engine)):
        if v is not None:
            kw[k] = v
    return _run_blender("render_image", scene_path, **kw)


@mcp.tool()
def blender_look(scene_path: str, output_path: str, frame: int = None,
                 percentage: int = 50) -> dict:
    """Quick low-res preview render to SEE the scene and check your work
    (official blender-mcp 'look' equivalent)."""
    kw = {"output_path": output_path, "percentage": percentage}
    if frame is not None:
        kw["frame"] = frame
    return _run_blender("look", scene_path, **kw)


@mcp.tool()
def blender_render_animation(scene_path: str, output_path: str,
                             frame_start: int = None, frame_end: int = None,
                             fps: int = None, resolution_x: int = None,
                             resolution_y: int = None) -> dict:
    """Render the animation range to an MP4 (H.264) at output_path."""
    kw = {"output_path": output_path}
    for k, v in (("frame_start", frame_start), ("frame_end", frame_end),
                 ("fps", fps), ("resolution_x", resolution_x),
                 ("resolution_y", resolution_y)):
        if v is not None:
            kw[k] = v
    return _run_blender("render_animation", scene_path, timeout=7200, **kw)


@mcp.tool()
def blender_animate_object(scene_path: str, name: str, keyframes: list) -> dict:
    """Insert keyframes: [{frame, location?, rotation_deg?, scale?}, ...]."""
    return _run_blender("animate_object", scene_path, name=name, keyframes=keyframes)


@mcp.tool()
def blender_execute_code(scene_path: str, code: str, save: bool = True) -> dict:
    """Execute arbitrary Blender Python (bpy) inside the .blend — the
    official blender-mcp execute_blender_code equivalent. Full API access:
    modelling, modifiers, particles, compositing, anything."""
    return _run_blender("execute_code", scene_path, code=code, save=save)


@mcp.tool()
def blender_save_copy(scene_path: str, output_path: str) -> dict:
    """Save a copy of the .blend to output_path."""
    return _run_blender("save_copy", scene_path, output_path=output_path)


@mcp.tool()
def blender_export_model(scene_path: str, output_path: str, format: str = "glb") -> dict:
    """Export scene as glb|gltf|obj|stl|fbx."""
    return _run_blender("export_model", scene_path,
                        output_path=output_path, format=format)


@mcp.tool()
def blender_import_model(scene_path: str, input_path: str) -> dict:
    """Import a glb/gltf/obj/stl/fbx model into the scene."""
    return _run_blender("import_model", scene_path, input_path=input_path)


@mcp.tool()
def blender_search_assets(query: str = "", asset_type: str = "hdris",
                          limit: int = 10) -> dict:
    """Search Poly Haven free assets (hdris|textures|models), no key needed.
    Returns asset ids usable with blender_import_hdri after download."""
    url = f"https://api.polyhaven.com/assets?t={asset_type}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "badix-blender-mcp"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except Exception as e:  # network may be unavailable on the server
        return {"error": f"Poly Haven search failed: {e}"}
    q = query.lower()
    hits = [{"id": k, "name": v.get("name"), "categories": v.get("categories")}
            for k, v in data.items()
            if not q or q in k.lower() or q in (v.get("name") or "").lower()]
    return {"count": len(hits), "assets": hits[:limit]}


@mcp.tool()
def blender_import_hdri(scene_path: str, input_path: str,
                        strength: float = None) -> dict:
    """Use an HDRI image file as the world environment lighting."""
    kw = {"input_path": input_path}
    if strength is not None:
        kw["strength"] = strength
    return _run_blender("import_hdri", scene_path, **kw)


if __name__ == "__main__":
    mcp.run()
