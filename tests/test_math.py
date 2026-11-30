r"""Math in LaTeX: every prompt asks for it, and backslashes survive JSON parsing and the database.

Raw strings below are exactly what Gemini sends: in JSON, LaTeX's \land must be written \\land.
"""
import json

import pytest

import db
import study_ai
from test_study_ai import FakeClient

LATEX = {
    "logic": r"$p \land q \to r$ and $\neg p$",
    "sets": r"$A \cup B$, $x \in A$",
    "boolean": r"$\overline{A}B + A\overline{B}$",
    "matrix": r"$$\begin{bmatrix} 1 & 2 \\ 3 & 4 \end{bmatrix}$$",
    "fraction": r"$\frac{a}{b} = x^{2}$",
}


def result_with_math():
    return {
        "subject": "Linear Algebra", "topic": "Matrices",
        "notes": [LATEX["matrix"], LATEX["boolean"], "Plain text stays plain."],
        "mcqs": [{"question": f"Which is true: {LATEX['logic']}?", "options": [LATEX["sets"], LATEX["fraction"], "b", "c"],
                  "answer": 0, "subtopic": "Logic", "explanation": LATEX["logic"]}],
        "flashcards": [{"front": LATEX["sets"], "back": LATEX["matrix"], "subtopic": "Sets"}],
    }


class RecordingClient(FakeClient):
    def generate_content(self, model, contents, config):
        self.contents = contents
        return super().generate_content(model, contents, config)


def test_every_prompt_has_the_latex_rules():
    rules = study_ai.MATH
    for example in (r"$p \land q \to r$", r"$\neg p$", r"$A \cup B$", r"$x \in A$", r"$\overline{A}B + A\overline{B}$",
                    r"\begin{bmatrix} 1 & 2 \\ 3 & 4 \end{bmatrix}", r"\frac{a}{b}", "x^{2}", "Plain words stay plain"):
        assert example in rules
    assert rules in study_ai.PROMPT
    fill = dict(source="S", existing="E", notes="N", subtopic="T", subject="X", total=5, plan="P",
                question="Q", options="O", chosen="C", answer="A")
    for template in (study_ai.FLASHCARD_PROMPT, study_ai.MCQ_PROMPT, study_ai.EXPLAIN_PROMPT,
                     study_ai.PRACTICE_PROMPT, study_ai.WHY_PROMPT):
        assert rules in template.format(**fill)


def test_image_pdf_path_asks_for_latex_too(tmp_path):
    """A PDF with formulas as images is sent as the PDF itself, with the same PROMPT."""
    client = RecordingClient([result_with_math()])
    study_ai.generate(client, tmp_path / "scanned.pdf")
    assert study_ai.MATH in client.contents[-1]


def test_latex_round_trips_through_json_and_the_database(tmp_path):
    data = result_with_math()
    client = FakeClient([json.dumps(data)])  # correctly escaped JSON, as asked
    parsed = study_ai.generate(client, tmp_path / "x.pdf")
    assert parsed == {**data, "gemini_file": None}
    nid = db.save_note(parsed)
    note = db.get_note(nid)
    assert note["notes"] == data["notes"] and note["mcqs"] == data["mcqs"]
    [card] = db.note_cards(nid)
    assert (card["front"], card["back"]) == (LATEX["sets"], LATEX["matrix"])


def test_forgotten_escapes_are_repaired():
    # The model wrote single backslashes: \n and \t would load as newline/tab, \l would not load at all.
    raw = r'{"a": "$\neg p \to q$", "b": "$\land$ and $\frac{1}{2}$"}'
    assert json.loads(study_ai.fix_latex_escapes(raw)) == {"a": r"$\neg p \to q$", "b": r"$\land$ and $\frac{1}{2}$"}


@pytest.mark.parametrize("raw", [
    json.dumps({"x": r"$p \land q$, $$\begin{bmatrix} 1 \\ 2 \end{bmatrix}$$"}),  # already right
    r'{"x": "line one\nline two", "y": "say \"hi\""}',  # no math: newline and quotes stay
    r'{"x": "costs $5", "y": "\tindented"}',  # a lone $ never spans two strings
])
def test_repair_leaves_correct_json_alone(raw):
    assert study_ai.fix_latex_escapes(raw) == raw
