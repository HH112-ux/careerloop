"""Attach Basecoat form control classes to Django-rendered form widgets.

Django's built-in auth forms and ModelForm widgets do not carry CSS classes,
and Basecoat deliberately styles native controls via the ``input``, ``select``
and ``textarea`` classes rather than global element selectors. This keeps the
integration in one small place without changing any form validation logic.
"""

from django import forms

CONTROL_CLASS = {
    forms.Textarea: "textarea",
    forms.Select: "select",
    forms.SelectMultiple: "select",
    forms.CheckboxInput: "input",
    forms.CheckboxSelectMultiple: "input",
    forms.RadioSelect: "input",
    forms.FileInput: "input",
    forms.ClearableFileInput: "input",
}
DEFAULT_CLASS = "input"


def style_form_fields(form):
    """Add the matching Basecoat control class to every widget in ``form``."""
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.HiddenInput):
            continue
        control = DEFAULT_CLASS
        for widget_type, class_name in CONTROL_CLASS.items():
            if isinstance(widget, widget_type):
                control = class_name
                break
        existing = widget.attrs.get("class", "")
        classes = existing.split()
        if control not in classes:
            widget.attrs["class"] = " ".join([*classes, control]).strip()
    return form
