"""Label sizes that the QL-820NWB can print."""
from brother_ql.labels import ALL_LABELS, Color, FormFactor

MODEL = "QL-820NWB"
KINDS = {FormFactor.ENDLESS: "continuous", FormFactor.DIE_CUT: "die-cut", FormFactor.ROUND_DIE_CUT: "round"}

# Label.works_with_model() raises NameError in brother_ql-inventree 1.3, so check the list directly.
LABELS = {
    label.identifier: label
    for label in ALL_LABELS
    if label.form_factor in KINDS
    and label.identifier != "12+17"
    and (not label.restricted_to_models or MODEL in label.restricted_to_models)
}


def is_continuous(label):
    return label.form_factor == FormFactor.ENDLESS


def is_round(label):
    return label.form_factor == FormFactor.ROUND_DIE_CUT


def is_red(label):
    return label.color == Color.BLACK_RED_WHITE


def display_name(label):
    width, length = label.tape_size
    if is_continuous(label):
        return f"{width}mm continuous" + (" (black/red roll)" if is_red(label) else "")
    if is_round(label):
        return f"{width}mm round"
    return f"{width} × {length}mm die-cut"
