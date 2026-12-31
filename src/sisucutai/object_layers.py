"""Compose named SAM masks, transparent cutouts and artwork on a common frame clock."""
from contextlib import ExitStack, closing
from dataclasses import fields
from functools import reduce

import cv2
from PIL import Image, ImageChops, ImageEnhance, ImageFilter

from . import foreground, graphics
from .core import ScoutError, digest, fingerprint, identifier, load, promote_folder, publish, require
from .install import staging
from .tracking import video as open_video


def _fields(obj, allowed):
    require(isinstance(obj, dict) and obj.keys() <= set(allowed),
            f"Expected an object with fields from {', '.join(allowed)}.")


def _ints(row, length):
    return isinstance(row, list) and len(row) == length and all(type(i) is int for i in row)


def _selection(controls):
    """Expand a shared box into one positive/negative prompt set per selected ID."""
    boxes = controls.pop("box", None)
    require(boxes and len(boxes) == 1, "Use exactly one --mask-box with --mask-select.")
    frame, x, y, r, b = boxes[0]
    points = {}
    for name, px, py in controls.pop("select"):
        require(px.isdecimal() and py.isdecimal() and len(px) <= 4 and len(py) <= 4,
                "Use integer --mask-select coordinates in thousandths.")
        pos = int(px), int(py)
        require(x <= pos[0] < r and y <= pos[1] < b and pos not in points,
                "Choose distinct --mask-select points inside the shared box.")
        points[pos] = identifier(name)
    exclusions = controls.pop("point", [])
    require(all(p[3] == 0 for p in exclusions), "Use --mask-select for positive points and --mask-point to exclude.")
    objects = []
    for name in dict.fromkeys(points.values()):
        prompts = [[frame, *pos, int(target == name)] for pos, target in points.items()]
        prompts.sort(key=lambda p: -p[3])
        objects.append(dict(id=name, mask=dict(point=prompts+exclusions)))
    return dict(boxes=boxes, objects=objects)


def _prompts(scene, defaults, path, start, frames, size):
    _fields(scene, ("objects", "boxes", "layers"))
    require(isinstance(scene.get("objects"), list) and scene["objects"], "Supply at least one object.")
    require(not {"point", "box"}.intersection(defaults), "Put boxes and point prompts in the object file.")
    plans = {}
    for item in scene["objects"]:
        _fields(item, ("id", "boxes", "mask"))
        name = identifier(item.get("id"))
        require(name not in plans, "Choose distinct object IDs.")
        boxes = item.get("boxes", scene.get("boxes"))
        require(isinstance(boxes, list) and boxes and all(_ints(row, 5) for row in boxes),
                f"Supply boxes as [frame, left, top, right, bottom] for {name}.")
        mask = item.get("mask", {})
        _fields(mask, [f.name for f in fields(foreground.MaskOptions)])
        for k, v in mask.items():
            if k == "point":
                require(isinstance(v, list) and all(_ints(row, 4) for row in v),
                        "Supply point prompts as [frame, x, y, label].")
            elif k == "crop":
                require(_ints(v, 4), "Supply crop as [left, top, right, bottom].")
            elif k not in ("device", "resize", "on_lost", "group"):
                require(type(v) in (float, int), f"Supply a number for {k}.")
        options = foreground.options(defaults | mask)
        seeds = graphics._boxes(boxes, frames)
        key, job = foreground.plan(path, start, frames, seeds, size, options)
        plans[name] = (key, job, options)
    return plans


def _defaults(names, html, split):
    if html and not split:
        return [dict(id="graphic", art="html", behind=names)]
    if not split:
        return [dict(id="foreground", objects=names)]
    layers = [dict(id=name, objects=[name]) for name in names]
    if html:
        label = "graphic"
        while label in names:
            label += "_"
        layers.insert(0, dict(id=label, art="html"))
    return layers


def _validate(layers, plans, html):
    require(isinstance(layers, list) and layers, "Supply at least one layer.")
    seen, uses_html = set(), False
    for layer in layers:
        require(isinstance(layer, dict), "Expected a layer object.")
        name = identifier(layer.get("id"))
        require(name not in seen, "Choose distinct layer IDs.")
        seen.add(name)
        if "art" in layer:
            _fields(layer, ("id", "art", "behind", "combine"))
            require(isinstance(layer["art"], str) and layer["art"], "Choose html or an RGBA artwork folder.")
            uses_html |= layer["art"] == "html"
            group = layer.get("behind")
            if "behind" not in layer:
                require("combine" not in layer, "Choose objects for the combination.")
                continue
        else:
            _fields(layer, ("id", "objects", "combine", "exposure", "saturation", "contrast", "blur", "invert"))
            group = layer.get("objects")
            for key, low, high in (("exposure", -4, 4), ("saturation", 0, 4), ("contrast", 0, 4), ("blur", 0, 100)):
                if key in layer:
                    v = layer[key]
                    require(type(v) in (float, int) and low <= v <= high, f"Use {key} between {low} and {high}.")
            require(type(layer.get("invert", False)) is bool, "Use a boolean for invert.")
        require(isinstance(group, list) and group and all(isinstance(s, str) and s in plans for s in group)
                and len(group) == len(set(group)), f"Select distinct known object IDs in layer {name}.")
        require(layer.get("combine", "union") in ("union", "intersection", "subtract"),
                "Use union, intersection or subtract.")
    require(bool(html) == uses_html, "Use --html with an art layer named by the value 'html'.")


def _combine(masks, layer, group):
    images = [masks[s] for s in group]
    mode = layer.get("combine", "union")
    if mode == "subtract" and len(images) > 1:
        return ImageChops.subtract(images[0], reduce(ImageChops.lighter, images[1:]))
    return reduce(ImageChops.darker if mode == "intersection" else ImageChops.lighter, images)


def _cutout(source, alpha, layer):
    rgb = source
    if "exposure" in layer:
        rgb = ImageEnhance.Brightness(rgb).enhance(2**layer["exposure"])
    if "saturation" in layer:
        rgb = ImageEnhance.Color(rgb).enhance(layer["saturation"])
    if "contrast" in layer:
        rgb = ImageEnhance.Contrast(rgb).enhance(layer["contrast"])
    if layer.get("blur"):
        rgb = rgb.filter(ImageFilter.GaussianBlur(layer["blur"]))
    if layer.get("invert"):
        alpha = ImageChops.invert(alpha)
    # Discard the hidden background while keeping straight RGB on soft edges.
    image = Image.new("RGBA", source.size)
    image.paste(rgb, mask=alpha.point([0]+[255]*255))
    image.putalpha(alpha)
    return image


def _read(cap, size):
    ok, frame = cap.read()
    require(ok, "Object video ends before the graphic.")
    if frame.shape[1::-1] != size:
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA if frame.shape[1] > size[0] else cv2.INTER_CUBIC)
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def _matte(size, rect, mask):
    alpha = Image.new("L", size)
    if mask is not None:
        x, y, r, b = rect
        patch = Image.fromarray(mask).resize((r-x, b-y), Image.Resampling.BILINEAR)
        alpha.paste(patch, rect)
    return alpha


def _paint(layer, source, masks, hidden, artwork, filename):
    if "art" not in layer:
        return _cutout(source, _combine(masks, layer, layer["objects"]), layer)
    path = artwork[layer["art"]]
    with Image.open(path if path.is_file() else path/filename) as im:
        image = im.convert("RGBA")
    if group := layer.get("behind"):
        if hidden.intersection(group):
            image.putalpha(0)
        else:
            keep = ImageChops.invert(_combine(masks, layer, group))
            image.putalpha(ImageChops.multiply(image.getchannel("A"), keep))
    return image


def _stream(name, scores, info, job, size, opts, stats):
    try:
        yield from foreground.mattes(scores, info, job, size, opts, stats)
    except ScoutError as exc:
        raise ScoutError(exc.code, f"{name}: {exc}", exc.hint, exc.status) from exc


def _compose(folder, size, frames, layers, artwork, path, start, streams, plans, split, auto_hide):
    with ExitStack() as stack:
        cap = None
        if any("objects" in layer for layer in layers):
            cap = stack.enter_context(open_video(path))
            require(not start or (cap.set(cv2.CAP_PROP_POS_FRAMES, start)
                    and round(cap.get(cv2.CAP_PROP_POS_FRAMES)) == start), "Cannot seek to the selected cutout.")
        if split:
            for i in range(len(layers)):
                (folder/"layers"/f"{i:03d}").mkdir(parents=True)
        for stream in streams.values():
            stack.enter_context(closing(stream))
        samples = zip(*streams.values(), strict=True) if streams else (() for _ in range(frames))
        for frame, rows in enumerate(samples):
            masks, hidden = {}, set()
            for name, (rect, mask) in zip(streams, rows, strict=True):
                if mask is None and plans[name][2].on_lost == "hide":
                    hidden.add(name)
                masks[name] = _matte(size, rect, mask)
            source = _read(cap, size) if cap is not None else None
            filename = f"{frame:04d}.png"
            result = None
            for i, layer in enumerate(layers):
                image = _paint(layer, source, masks, hidden, artwork, filename)
                if auto_hide and hidden and "art" in layer:
                    image.putalpha(0)
                if split:
                    image.save(folder/"layers"/f"{i:03d}"/filename, compress_level=2)
                result = image if result is None else Image.alpha_composite(result, image)
            result.save(folder/filename, compress_level=2)


def _artwork(root, layers, size, frames):
    paths, keys = {}, {}
    for layer in layers:
        name = layer.get("art")
        if not name or name == "html" or name in paths:
            continue
        path = (root/name).resolve()
        require(path.is_relative_to(root), "Keep layer artwork inside the data root.")
        if path.is_dir():
            graphics.validate(path, size, frames)
            keys[name] = [fingerprint(path/f"{i:04d}.png") for i in range(frames)]
        else:
            require(path.is_file() and path.suffix.lower() == ".png", "Choose a PNG or RGBA frame directory.")
            with Image.open(path) as im:
                require(im.format == "PNG" and im.size == size, "Match the layer PNG to the requested size.")
                im.verify()
            keys[name] = fingerprint(path)
        paths[name] = path
    return paths, keys


def split_paths(path, size, frames, ids):
    """Derive all output paths from numeric indices, never from editable metadata."""
    require(isinstance(ids, list) and ids and all(identifier(s) for s in ids) and len(ids) == len(set(ids)),
            "Invalid graphics layer IDs.")
    paths = []
    for i, name in enumerate(ids):
        folder = path/"layers"/f"{i:03d}"
        require(folder.resolve() == folder, "Unsafe graphics layer folder.")
        graphics.validate(folder, size, frames)
        paths.append((name, folder))
    return paths


def render(cfg, project, objects, size, frames, video, start, controls, split, html, aspect, hd, three, boxes):
    if "select" in controls:
        require(objects is None, "Use --mask-select or --objects separately.")
        scene = _selection(controls)
    else:
        recipe = (cfg.root/objects).resolve()
        require(recipe.is_relative_to(cfg.root) and recipe.is_file() and recipe.suffix.lower() == ".json",
                "Choose a local JSON file inside the data root.")
        scene = load(recipe)
    require(html or not (three or boxes), "Use --three and --track-box with --html.")
    if isinstance(scene, dict) and set(scene) == {"layers"}:
        require(not controls and (boxes or not (video or start)), "Use only artwork when stacking existing layers.")
        path, plans = None, {}
    else:
        path = graphics.video_path(cfg.root, video, start)
        plans = _prompts(scene, controls, path, start, frames, size)
    layers = scene.get("layers", _defaults(list(plans), html, split))
    _validate(layers, plans, html)
    artwork, keys = _artwork(cfg.root, layers, size, frames)
    result = dict(size=list(size), frames=frames, fps=30, seconds=frames/30, objects={}, layers=layers, start=start)
    if split:
        result["split_layers"] = [layer["id"] for layer in layers]
    if html:
        graphic = graphics.render(cfg, project, html, aspect, frames, hd, three=three, boxes=boxes,
                                  video=video if boxes else None, start=start if boxes else 0)
        keys["html"] = graphic["art"]
        artwork["html"] = cfg.root/graphic["art"]
        result.update({k: graphic[k] for k in ("versions", "webgl", "tracking") if k in graphic})
        result["graphic_art"] = graphic["art"]
    auto_hide = bool(split and html and "layers" not in scene)
    prompts = {name: [key, vars(opts)] for name, (key, _, opts) in plans.items()}
    parent = (cfg.analysis_dir(project)/"graphics").resolve()
    dest = parent/digest("objects-2", size, frames, prompts, layers, keys, split, auto_hide)
    require(parent.is_relative_to(cfg.root) and dest.resolve() == dest, "Invalid graphics folder.")
    result["art"] = dest.relative_to(cfg.root).as_posix()
    if dest.exists():
        graphics.validate(dest, size, frames)
        if split:
            split_paths(dest, size, frames, result["split_layers"])
        saved = load(dest/"graphics.json")
        for stats in saved["objects"].values():
            stats["scores_reused"] = True
        return dict(saved, reused=True)

    parent.mkdir(parents=True, exist_ok=True)
    streams = {}
    for name, (key, job, opts) in plans.items():
        scores, info = foreground.cached(cfg.root, parent, path, key, job)
        stats = result["objects"][name] = {}
        streams[name] = _stream(name, scores, info, job, size, opts, stats)
    with staging(parent) as stage:
        _compose(stage, size, frames, layers, artwork, path, start, streams, plans, split, auto_hide)
        graphics.validate(stage, size, frames)
        publish(stage/"graphics.json", result)
        promote_folder(stage, dest)
    return dict(result, reused=False)
