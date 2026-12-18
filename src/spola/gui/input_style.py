"""Shared geometry of single-line GTK fields."""

_CSS = """
entry,
spinbutton.horizontal > text {
    padding-left: 9px;
    padding-right: 9px;
}

entry > text,
spinbutton.horizontal > text {
    padding-top: 1px;
    padding-bottom: 0;
}
"""


def load_input_style(display):
    """Keep the text inset the same in plain entries and spin buttons."""
    from gi.repository import Gtk

    provider = Gtk.CssProvider()
    if hasattr(provider, "load_from_string"):
        provider.load_from_string(_CSS)
    else:
        provider.load_from_data(_CSS.encode("utf-8"))
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    return provider


def align_number(field, *labels):
    """Use Casa's trailing alignment and align any adjacent labels to the baseline."""
    field.set_alignment(1.0)
    if labels:
        align_label_baseline(field, *labels)
    return field


def align_label_baseline(field, *labels):
    """Share the field's text baseline with its neighbours in a row."""
    from gi.repository import Gtk

    baseline = getattr(Gtk.Align, "BASELINE_CENTER", Gtk.Align.BASELINE)
    for widget in (field, *labels):
        widget.set_valign(baseline)
