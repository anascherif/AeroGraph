"""What the second detector (pipeline.wide_detector) may name, and how sure it must be.

The scores come from scripts/check_wide_detector.py on 564 LVIS photos: a name
is here only if it was right about four times in five or better at its score.
The model knows more names than these. It keeps mistaking phones for wallets
and never found a broom, a ladder or a pole, so those are left out: hearing a
wrong name is worse than hearing none. LVIS does not label the last group,
which was judged by eye on a few photos each.
"""

from __future__ import annotations

from typing import Iterable

WIDE: dict[str, float] = {
    "cat": 0.35, "dog": 0.35,
    "glasses": 0.30, "watch": 0.40, "hat": 0.45, "shoe": 0.30, "pen": 0.50, "ball": 0.45,
    "desk": 0.40, "cabinet": 0.65, "stool": 0.35, "lamp": 0.35, "mirror": 0.35, "curtain": 0.30,
    "pillow": 0.35, "blanket": 0.35, "towel": 0.45, "fan": 0.30, "radiator": 0.45, "air conditioner": 0.55,
    "washing machine": 0.45, "dishwasher": 0.45, "kettle": 0.30, "toaster": 0.40, "coffee machine": 0.50,
    "blender": 0.35, "stove": 0.40, "frying pan": 0.45, "plate": 0.40, "cutting board": 0.35,
    "bathtub": 0.40, "faucet": 0.50, "toilet paper": 0.45,
    "box": 0.45, "trash can": 0.40, "bucket": 0.40, "laundry basket": 0.50, "printer": 0.35,
    "bread": 0.40, "egg": 0.35, "tomato": 0.35, "lemon": 0.45,
    "wheelchair": 0.30, "stroller": 0.35, "traffic cone": 0.40, "traffic light": 0.40,
    "fire hydrant": 0.35, "fire extinguisher": 0.35,
    # Judged by eye.
    "door": 0.45, "door handle": 0.45, "window": 0.45, "power outlet": 0.45, "rug": 0.50, "nightstand": 0.60,
    "cooking pot": 0.55, "headphones": 0.50, "speaker": 0.50, "soap dispenser": 0.50, "tissue box": 0.50,
    "slipper": 0.45,
}

# The desk may be a "dining table" to the fast detector.
WIDE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "desk": ("desk", "dining table"),
    "spectacles": ("glasses",), "reading glasses": ("glasses",), "specs": ("glasses",),
    "tap": ("faucet",), "bath": ("bathtub",), "tub": ("bathtub",),
    "bin": ("trash can",), "rubbish bin": ("trash can",), "trash": ("trash can",), "garbage can": ("trash can",),
    "cooker": ("stove",), "hob": ("stove",), "pan": ("frying pan", "cooking pot"),
    "pot": ("cooking pot",), "saucepan": ("cooking pot",),
    "socket": ("power outlet",), "outlet": ("power outlet",), "wall socket": ("power outlet",),
    "cushion": ("pillow",), "cupboard": ("cabinet",), "carpet": ("rug",), "mat": ("rug",),
    "light": ("lamp",), "doorknob": ("door handle",), "handle": ("door handle",),
    "washer": ("washing machine",), "soap": ("soap dispenser",), "tissues": ("tissue box",),
    "pram": ("stroller",), "bedside table": ("nightstand",),
}

_active: frozenset[str] = frozenset()


def enable(names: Iterable[str]) -> None:
    """Which of them the loaded model can see; none until it is loaded."""
    global _active
    _active = frozenset(names) & WIDE.keys()


def active() -> frozenset[str]:
    return _active
