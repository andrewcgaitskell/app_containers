"""Christmas lights page (issue #4): choose and edit patterns for the WLED
tree and the Govee string.

Open to the LAN without login, like the rest of the app (a deliberate
choice). Actions are POSTed HTML forms that redirect back to the page;
errors re-render the page with status 400.

GET  /xmaslights                          the page
GET  /xmaslights/api/status               JSON: device status and patterns
POST /xmaslights/api/activate             device (or "all": every device, in
                                          step), pattern
POST /xmaslights/api/stop                 device (WLED returns to its own effect)
POST /xmaslights/api/blackout             device (all lights off: plays the
                                          built-in blackout pattern)
POST /xmaslights/api/patterns             definition (pattern JSON): create or replace
POST /xmaslights/api/patterns/<name>/delete
POST /xmaslights/api/layout               device, layout (layout JSON, see
                                          xmaslights/layout.py); {"runs": []} clears
"""
import json
import logging

from quart import Blueprint, current_app, jsonify, redirect, render_template, request, url_for

from blueprints.temperature_plot import get_pool
from xmaslights import store
from xmaslights.layout import covered
from xmaslights.manager import LightManager

bp = Blueprint("xmaslights", __name__)

DEVICE_LABELS = {
    "tree": ("Tree", "WLED, DDP", "WLED_HOST"),
    "govee": ("Govee string", "LAN API", "GOVEE_HOST"),
}


def manager() -> LightManager:
    """The app's LightManager, or an empty one if startup didn't make one."""
    return current_app.config.get("XMASLIGHTS") or LightManager({})


async def _page(error=None, status=200):
    lights = manager()
    state = lights.status()
    pool = await get_pool()
    patterns = await store.list_patterns(pool)
    devices = []
    for name in store.DEVICES:
        label, kind, env = DEVICE_LABELS[name]
        entry = {"name": name, "label": label, "kind": kind, "env": env,
                 "status": state.get(name)}
        if name in lights.devices:
            count = lights.devices[name].config.count
            layout = state[name]["layout"]
            entry["count"] = count
            entry["covered"] = covered(layout) if layout else None
            entry["layout_json"] = json.dumps(layout or example_layout(count), indent=2)
        devices.append(entry)
    for pattern in patterns:
        pattern["json"] = json.dumps(pattern, indent=2)
        pattern["active_on"] = [d for d, s in state.items() if s["pattern"] == pattern["name"]]
    example = json.dumps(store.SEED_PATTERNS[1] | {"name": "my-pattern"}, indent=2)
    body = await render_template("xmaslights.html", devices=devices, patterns=patterns,
                                 error=error, example=example,
                                 several=len(lights.devices) > 1)
    return body, status


def example_layout(count, runs=4):
    """A starting point to edit: `runs` zig-zag runs a quarter of the way
    round the tree from each other, sharing out `count` pixels."""
    sizes = [count // runs + (1 if i < count % runs else 0) for i in range(runs)]
    return {"runs": [
        {"pixels": size, "angle": 360 * i // runs, "up": i % 2 == 0}
        for i, size in enumerate(sizes) if size
    ]}


def _back():
    return redirect(url_for("xmaslights.page"), code=303)


async def _device_from_form(form):
    device = form.get("device", "")
    if device not in store.DEVICES:
        raise store.PatternError(f"device must be one of: {', '.join(store.DEVICES)}")
    if not manager().configured(device):
        raise store.PatternError(
            f"{device} isn't set up: set {DEVICE_LABELS[device][2]} in compose/.env"
        )
    return device


@bp.route("/xmaslights")
async def page():
    return await _page()


@bp.route("/xmaslights/api/status")
async def status():
    patterns = await store.list_patterns(await get_pool())
    return jsonify({"devices": manager().status(), "patterns": patterns})


@bp.route("/xmaslights/api/activate", methods=["POST"])
async def activate():
    form = await request.form
    try:
        pool = await get_pool()
        name = form.get("pattern", "")
        lights = manager()
        if form.get("device") == "all":
            if not lights.devices:
                raise store.PatternError("no lights are set up: set WLED_HOST or GOVEE_HOST")
            for device in lights.devices:
                await store.set_active(pool, device, name)  # checks the pattern exists
            await lights.activate_all(await store.get_pattern(pool, name))
        else:
            device = await _device_from_form(form)
            await store.set_active(pool, device, name)  # checks the pattern exists
            await lights.activate(device, await store.get_pattern(pool, name))
    except store.PatternError as e:
        return await _page(error=str(e), status=400)
    return _back()


@bp.route("/xmaslights/api/stop", methods=["POST"])
async def stop():
    form = await request.form
    try:
        device = await _device_from_form(form)
        await store.set_active(await get_pool(), device, None)
        await manager().stop(device)
    except store.PatternError as e:
        return await _page(error=str(e), status=400)
    return _back()


@bp.route("/xmaslights/api/blackout", methods=["POST"])
async def blackout():
    form = await request.form
    try:
        device = await _device_from_form(form)
        await store.set_active(await get_pool(), device, store.BLACKOUT_NAME)
        await manager().activate(device, dict(store.BLACKOUT))
    except store.PatternError as e:
        return await _page(error=str(e), status=400)
    return _back()


@bp.route("/xmaslights/api/patterns", methods=["POST"])
async def save():
    form = await request.form
    try:
        try:
            definition = json.loads(form.get("definition", ""))
        except ValueError as e:
            raise store.PatternError(f"pattern isn't valid JSON: {e}") from None
        pattern = await store.save_pattern(await get_pool(), definition)
    except store.PatternError as e:
        return await _page(error=str(e), status=400)
    # A device playing this pattern picks up the edit straight away.
    lights = manager()
    for device, state in lights.status().items():
        if state["pattern"] == pattern["name"]:
            await lights.activate(device, pattern)
    return _back()


@bp.route("/xmaslights/api/patterns/<name>/delete", methods=["POST"])
async def delete(name):
    try:
        deleted = await store.delete_pattern(await get_pool(), name)
    except store.PatternError as e:
        return await _page(error=str(e), status=400)
    if not deleted:
        return await _page(error=f"no pattern called {name!r}", status=400)
    lights = manager()
    for device, state in lights.status().items():
        if state["pattern"] == name:
            await lights.stop(device)
    logging.info("xmaslights: deleted pattern %s", name)
    return _back()


@bp.route("/xmaslights/api/layout", methods=["POST"])
async def layout():
    form = await request.form
    try:
        device = await _device_from_form(form)
        try:
            definition = json.loads(form.get("layout", ""))
        except ValueError as e:
            raise store.PatternError(f"layout isn't valid JSON: {e}") from None
        saved = await store.save_layout(await get_pool(), device, definition)
    except store.PatternError as e:
        return await _page(error=str(e), status=400)
    await manager().set_layout(device, saved if saved["runs"] else None)
    return _back()
