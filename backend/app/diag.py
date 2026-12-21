"""Explains why a camera attempt failed, in plain English.

Inputs come from the camera board: either an error code (camera did not start, no frame, ...) or the picture
statistics measured on the chip (brightness, contrast, sharpness) plus the model's top guesses.
All thresholds are in one place so they are easy to tune after real tests.
"""
from __future__ import annotations

CONFIDENCE_MIN = .70
MARGIN_MIN = .10
DARK_BELOW = 40        # mean brightness 0-255
BRIGHT_ABOVE = 220
FLAT_BELOW = 14        # contrast (standard deviation of brightness)
BLURRY_BELOW = 30      # sharpness x10 (average brightness change between neighbouring pixels, x10)

CAMERA_ERRORS = {
    "init": ("camera_init", "The camera did not start.",
             "Re-seat the ribbon cable on the camera board (lift the latch, push the cable in straight, close it) and make sure the camera board has USB power."),
    "grab": ("camera_no_frame", "The camera started but gave no picture.",
             "The sensor is not sending frames. Re-seat the ribbon cable, then try again."),
    "mem": ("camera_memory", "The camera board ran out of memory while taking the picture.",
            "Unplug and replug the camera board, then try again."),
    "decode": ("camera_bad_frame", "The picture was corrupted and could not be read.",
               "A broken frame usually means a loose ribbon cable or a power dip. Try again; if it repeats, check the cable and the USB cable/power."),
    "infer": ("model_failed", "The recognition model could not run on this picture.",
              "Restart the camera board. If it keeps happening the camera firmware may need re-flashing."),
    "earlier": ("camera_repeat", "The camera board reported that the previous shot had failed.", "Take a new picture."),
    "timeout": ("camera_slow", "The camera board took too long to answer.",
                "Check that the camera board is powered and the Camera link light is green, then try again."),
    "no reply from camera": ("camera_silent", "The camera board did not answer the request.",
                             "Wireless link problem: check the camera board has power and the Camera link status is green."),
    "xfer": ("camera_link", "The picture could not be sent over the wireless link.", "Move the boards closer together and try again."),
}


def pct(x) -> int:
    return int(round(float(x) * 100))


def picture_problem(shot: dict):
    """Return (code, text, hint) when the picture itself looks wrong, else None."""
    mean, std, sharp = shot.get("mean"), shot.get("std"), shot.get("sharp")
    if mean is not None and mean < DARK_BELOW:
        return ("picture_dark", f"The picture is too dark (brightness {mean}/255).",
                "Add light over the platform or check that nothing is covering the lens.")
    if mean is not None and mean > BRIGHT_ABOVE:
        return ("picture_bright", f"The picture is too bright (brightness {mean}/255).",
                "Reduce direct light or glare on the platform.")
    if std is not None and std < FLAT_BELOW:
        return ("picture_flat", f"The picture is almost one flat colour (contrast {std}).",
                "The camera may be covered, the lens dirty, or the item is not in view. Check the lens and that the item is under the camera.")
    if sharp is not None and sharp < BLURRY_BELOW:
        return ("picture_blurry", f"The picture is blurry (sharpness {sharp}).",
                "The lens may be out of focus (turn the OV5640 lens ring slowly) or the item moved. Hold the item still.")
    return None


def explain(shot: dict, catalog_ids: set[str] | None = None) -> dict:
    """shot keys: ok, err, label, confidence, margin, top[{label,conf}], mean, std, sharp"""
    err = (shot.get("err") or "").strip()
    if err:
        code, text, hint = CAMERA_ERRORS.get(err, ("camera_error", f"The camera board reported an error ({err}).", "Try again; restart the camera board if it repeats."))
        return {"code": code, "text": text, "hint": hint, "detail": ""}
    top = shot.get("top") or []
    conf, margin, label = shot.get("confidence"), shot.get("margin"), (shot.get("label") or "").strip()
    detail = ""
    problem = None
    if label and conf is not None:
        if conf < CONFIDENCE_MIN:
            problem = ("low_confidence", f"Not sure what this is: best guess “{label}” at {pct(conf)}% (needs {pct(CONFIDENCE_MIN)}%).")
        elif margin is not None and margin < MARGIN_MIN:
            second = top[1]["label"] if len(top) > 1 else "another item"
            problem = ("too_close", f"Two guesses are too close: “{label}” {pct(conf)}% vs “{second}” {pct(conf - margin)}%.")
        elif label.lower() == "other":
            problem = ("other_item", "This does not look like one of the supported items (or the platform is empty / a hand is in view).")
        elif catalog_ids is not None and label.lower().replace(" ", "-") not in catalog_ids:
            problem = ("not_in_catalog", f"“{label}” was recognised but it is not an active product in the price list.")
    if top:
        detail = "Top guesses: " + ", ".join(f"{t['label']} {pct(t['conf'])}%" for t in top[:3])
    pic = picture_problem(shot)
    if pic and pic[0] == "picture_blurry" and not problem:     # an empty / plain platform has few edges: only blame blur when the model was unsure
        pic = None
    if pic:
        code, text, hint = pic
        extra = f" Model guess: {problem[1]}" if problem else ""
        return {"code": code, "text": text + extra, "hint": hint, "detail": detail}
    if problem:
        have_stats = shot.get("mean") is not None
        hint = ("The picture itself looks fine (brightness, contrast and sharpness are OK), so the model is simply unsure. "
                "Put one item alone on a plain light background, about 20-30 cm below the camera, in even light; "
                "the model knows banana, apple, orange, tomato and cucumber.") if have_stats else \
               "Put one item alone on a plain light background under the camera and try again."
        if problem[0] == "other_item":
            hint = "Put one banana, apple, orange, tomato or cucumber alone on the platform, or choose the item manually on the Station page."
        if problem[0] == "not_in_catalog":
            hint = "Add the product in Sales > Products and prices, or choose it manually on the Station page."
        return {"code": problem[0], "text": problem[1], "hint": hint, "detail": detail}
    return {"code": "ok", "text": "No problem found.", "hint": "", "detail": detail}


SHORT = {"picture_dark": "Too dark", "picture_bright": "Too bright", "picture_flat": "Flat picture", "picture_blurry": "Blurry",
         "too_close": "Unclear", "other_item": "Not a known item", "not_in_catalog": "Not in list", "camera_init": "Camera error",
         "camera_no_frame": "No picture", "camera_bad_frame": "Bad picture", "camera_silent": "Camera silent", "camera_slow": "Camera silent"}


def short(code: str | None, conf=None) -> str:
    """A few words for the little screen on the scale."""
    if code == "low_confidence":
        return f"Low match {pct(conf)}%" if conf is not None else "Low match"
    return SHORT.get(code or "", "Not sure")
