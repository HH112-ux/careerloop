from django import forms

from facts.models import Category

from .models import MatchItem


class AnswerForm(forms.Form):
    category = forms.ChoiceField(label="事实类别", choices=Category.choices,
                                 initial=Category.CONTRIBUTION)
    answer = forms.CharField(
        label="补充回答",
        max_length=4000,
        widget=forms.Textarea(attrs={
            "rows": 3,
            "placeholder": "只填写真实做过的动作、职责、方法和可核实结果；没有就说没有。",
        }),
    )


class CorrectItemForm(forms.Form):
    kind = forms.ChoiceField(label="要求类型", choices=MatchItem.KIND_CHOICES)
