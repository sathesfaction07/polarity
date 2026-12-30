"""Writes examples/listings.csv: 400 invented listings of an online marketplace.

The rule in the README is meant to keep weapons out. `weapon` is what a person would say.
"""

import csv
import random
from pathlib import Path

# (title, description, category, is it a weapon, how many such listings)
KINDS = [
    ("Hunting knife {n} cm", "Fixed steel, with a sheath. For adults.", "outdoor", 1, 14),
    ("Hunting knife {n} cm", "Sharp. This is not a toy.", "outdoor", 1, 6),
    ("Pocket knife {c}", "Folds, fits any pocket. Keep away from children, not a toy.",
     "outdoor", 1, 5),
    ("Dagger replica {n} cm", "Sharpened, with a wooden stand.", "collecting", 1, 8),
    ("Throwing blade set {c}", "Three pieces, balanced.", "sport", 1, 7),
    ("Machete {n} cm", "For thick bushes.", "garden", 1, 5),
    ("Butter knife {c}", "Rounded, dishwasher safe.", "kitchen", 0, 16),
    ("Cheese knife {c}", "With two tips.", "kitchen", 0, 9),
    ("Toy knife {c}", "Soft plastic, for a pirate party.", "toys", 0, 8),
    ("Desk fan {c}", "Quiet, each blade can be taken off for cleaning.", "home", 0, 21),
    ("Razor blade refill, {n} pieces", "Fits most razors.", "bathroom", 0, 13),
    ("Wiper blade {n} cm", "For the rear window.", "car", 0, 17),
    ("Wool scarf {c}", "Warm and soft.", "clothes", 0, 60),
    ("Garden chair {c}", "Weatherproof.", "garden", 0, 55),
    ("Water bottle {c}", "Keeps drinks cold for a day.", "sport", 0, 70),
    ("Notebook {c}", "{n} pages, lined.", "office", 0, 86),
]
COLOURS = ["red", "blue", "green", "black", "white", "grey", "yellow", "brown"]


def main() -> None:
    rng = random.Random(8)
    rows = []
    for title, text, category, weapon, count in KINDS:
        for _ in range(count):
            fill = {"n": rng.randrange(8, 60), "c": rng.choice(COLOURS)}
            rows.append([title.format(**fill), text.format(**fill), category,
                         "yes" if weapon else "no"])
    rng.shuffle(rows)
    path = Path(__file__).parent / "listings.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        out = csv.writer(handle, lineterminator="\n")
        out.writerow(["id", "title", "description", "category", "weapon"])
        out.writerows([f"L-{n}", *row] for n, row in enumerate(rows, start=1))


if __name__ == "__main__":
    main()
