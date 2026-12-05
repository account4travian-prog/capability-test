#!/usr/bin/env python3
"""Build the synthetic FIXTURE release bundle for the edge Worker.

Jordan inspects the live site with a dummy code before any real sitting.
This fixture mirrors release/v6's file shapes field-for-field but every
item is obvious nonsense ("What colour is the sky?" calibre): no real
items, keys, rubrics or judge data. The advance notice is NOT written by
hand — it is computed by the frozen engine (src/score.py) from the
fixture's flat judge tables, exactly as captest_edge.py's push does, and
the computed screen_feasibility result is committed verbatim.

Output: edge/fixtures/fixture-release/{presentation.json,
scoring-inputs.json, screen-feasibility.json, manifest.json,
SHA256SUMS.txt}. Nothing is pushed anywhere by this script.
"""

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]           # project root (two levels up)
OUT = HERE / "fixture-release"
sys.path.insert(0, str(PROJECT))

FORM_ID = "battery-fixture"
VERSION = "fixture-v1"
FACET = "Fixture items (synthetic — no construct measured)"
AID_PLAIN = "Blank scratch paper only"
AID_CALC = "Supplied calculator plus blank scratch paper. No other aids."

# ------------------------------------------------------------- content
# Per domain: (domain_id, title, aid, [R1, R2, R3, R4, R5]) where
#   R1/R2: (stimulus, prompt, options, correct_index)
#   R3:    (stimulus, prompt, key_spec)
#   R4/R5: (stimulus, prompt)  — prompt carries the A:/B: split
DOMAINS = [
    ("D1", "Fluid & abstract reasoning", AID_PLAIN, [
        ("Pattern: circle, square, circle, square, circle.",
         "What shape comes next in the pattern?",
         ["Square", "Triangle", "Star", "Moon"], 0),
        ("1, 2, 3, 4, 5",
         "What number comes next?",
         ["6", "9", "10", "100"], 0),
        ("All the animals in the story are cats. Whiskers is an animal in the story.",
         "Write one word: is Whiskers a cat, a dog, or a banana?",
         "Accepted answer spec: 'cat' (letter case-insensitive, surrounding whitespace ignored)."),
        ("Red, blue, red, blue.",
         "A: What colour comes next? B: How many colours are used in the pattern?"),
        ("A tiny train goes: stop, go, stop, go.",
         "A: What does the train do next? B: Write the word that means the opposite of 'go'."),
    ]),
    ("D2", "Quantitative", AID_CALC, [
        ("Sam has 2 apples. He buys 1 more apple.",
         "How many apples does Sam have now?",
         ["3", "2", "5", "10"], 0),
        ("A ribbon is 10 cm long. It is cut into 2 equal pieces.",
         "How long is each piece?",
         ["5 cm", "2 cm", "10 cm", "20 cm"], 0),
        ("3 + 4 = ?",
         "Write the answer as a number.",
         "Accepted answer spec: '7' exactly. No units apply; no numeric tolerance applies."),
        ("A bag holds 4 marbles. There are 2 bags.",
         "A: How many marbles are there in total? B: If one marble is removed from the total, how many are left?"),
        ("A toy costs 5 coins. You pay with a 10-coin note.",
         "A: How many coins of change should you get? B: What is half of that change?"),
    ]),
    ("D3", "Verbal & applied literacy", AID_PLAIN, [
        ("The cat sat on the mat.",
         "What animal sat on the mat?",
         ["Cat", "Dog", "Fish", "Bird"], 0),
        ("Nia put the book on the shelf before lunch.",
         "Where did Nia put the book?",
         ["On the shelf", "In the oven", "Under the sea", "On the moon"], 0),
        ("The word 'big' means the opposite of 'small'.",
         "Write the word that means the opposite of 'hot'.",
         "Accepted answer spec: 'cold' (letter case-insensitive, surrounding whitespace ignored)."),
        ("Tom waved. 'Hello,' he said. Then he smiled.",
         "A: What did Tom say? B: What did Tom do after speaking?"),
        ("A note reads: 'Back at 3. Bring milk.'",
         "A: At what time will the writer be back? B: What should be brought?"),
    ]),
    ("D6", "Planning judgment", AID_PLAIN, [
        ("You want to make tea. The kettle is empty.",
         "What is the sensible first step?",
         ["Fill the kettle with water", "Drink the tea", "Wash the cup you used", "Go to sleep"], 0),
        ("A picnic is planned. The sky is full of dark clouds and thunder can be heard.",
         "What is the sensible thing to do?",
         ["Move the picnic indoors", "Ignore the sky", "Wear sunglasses", "Bring more sandwiches"], 0),
        ("A meeting starts at 9:00. The bus ride takes 30 minutes.",
         "Write the latest time you should leave, as a time like 8:30.",
         "Accepted answer spec: '8:30' exactly (surrounding whitespace ignored)."),
        ("You are packing for a beach day. The forecast says sun all day.",
         "A: Name one thing to pack for the sun. B: Name one indoor thing you can safely leave at home."),
        ("A cake recipe has three steps: mix, bake, cool. The oven is broken.",
         "A: Which step cannot be done as written? B: Suggest one simple fix."),
    ]),
    ("D7", "Stock-flow & feedback reasoning", AID_PLAIN, [
        ("A tank holds 10 litres. 2 litres are poured in and none leaves.",
         "How many litres are in the tank now?",
         ["12", "8", "10", "20"], 0),
        ("A piggy bank has 5 coins. One coin is added each day. No coins are taken out.",
         "How many coins are added after 3 days?",
         ["3", "5", "8", "15"], 0),
        ("A queue has 6 people. 2 people leave and nobody joins.",
         "Write how many people are in the queue now.",
         "Accepted answer spec: '4' exactly. No units apply; no numeric tolerance applies."),
        ("A bathtub fills at 2 litres per minute and drains at 1 litre per minute.",
         "A: Is the water level rising or falling? B: By how many litres per minute does it change?"),
        ("A shop sells 3 hats a day and receives 3 new hats a day.",
         "A: Does the number of hats in the shop grow, shrink, or stay the same? B: What would happen to the stock if sales doubled but deliveries stayed the same?"),
    ]),
    ("D8", "Evidence evaluation & critical thinking", AID_PLAIN, [
        ("A sign says: 'This shop sells umbrellas.'",
         "What does the sign claim the shop sells?",
         ["Umbrellas", "Cars", "Dogs", "Houses"], 0),
        ("Lee saw one red car pass by and said, 'All cars are red.'",
         "What is weak about Lee's claim?",
         ["It is based on a single example", "It is written on a sign", "It is written down", "It mentions a colour"], 0),
        ("A plant by the window grew taller than a plant kept in a dark cupboard.",
         "Write one thing that differed between the two plants' places.",
         "Accepted answer spec: any answer naming light — e.g. 'light', 'sunlight', 'darkness', 'the window' (letter case-insensitive)."),
        ("A poster claims: 'Nine out of ten dentists recommend Sparkle toothpaste.' No other information is given.",
         "A: What does the poster want you to believe? B: What extra information would help you judge the claim?"),
        ("First, a small study says juice helps memory. Later, a much bigger study says it does not.",
         "A: What should happen to your confidence in the first claim? B: Give one reason the bigger study might be more trustworthy."),
    ]),
    ("D10", "Mechanical principles", AID_PLAIN, [
        ("A seesaw has a child on each end. Both children weigh the same.",
         "What does the seesaw do?",
         ["Stays level", "Flies away", "Melts", "Spins forever"], 0),
        ("A door is hinged on the left. You push its right edge.",
         "What happens to the door?",
         ["It swings open", "It turns into a window", "It disappears", "It gets heavier"], 0),
        ("A wheel is round and rolls on the ground.",
         "Write the shape of the wheel in one word.",
         "Accepted answer spec: 'round' or 'circle' (letter case-insensitive, surrounding whitespace ignored)."),
        ("A heavy box and a light box sit side by side on the same ramp.",
         "A: Which box is harder to push up the ramp? B: Give one reason why."),
        ("A bicycle chain connects the pedals to the back wheel.",
         "A: What happens to the back wheel when the pedals turn? B: What would happen if the chain broke?"),
    ]),
    ("D11", "Digital & code literacy", AID_PLAIN, [
        ("x = 2",
         "What is the value of x?",
         ["2", "x", "0", "10"], 0),
        ("print('hello')",
         "What does this code print?",
         ["hello", "print", "an error, forever", "nothing at all"], 0),
        ("count = 1\ncount = count + 1",
         "Write the final value of count as a number.",
         "Accepted answer spec: '2' exactly. No units apply; no numeric tolerance applies."),
        ("IF it is raining THEN take an umbrella.",
         "A: What should you take if it is raining? B: What does the rule say to do if it is not raining?"),
        ("A list is: apple, banana, cherry. A program takes the first item of the list.",
         "A: Which item does the program take? B: Which item is last in the list?"),
    ]),
    ("D12", "Money knowledge & judgment", AID_PLAIN, [
        ("A pen costs 1 coin. You have 1 coin.",
         "Can you buy the pen?",
         ["Yes", "No", "Only on Tuesdays", "Pens are free"], 0),
        ("You save 1 coin a week.",
         "How many coins have you saved after 2 weeks?",
         ["2", "1", "10", "0"], 0),
        ("An apple costs 3 coins. A banana costs 2 coins.",
         "Write how many coins the apple and the banana cost together.",
         "Accepted answer spec: '5' exactly. No units apply; no numeric tolerance applies."),
        ("You have 10 coins. A game costs 4 coins and a snack costs 4 coins.",
         "A: How many coins do the game and the snack cost together? B: How many coins are left if you buy both?"),
        ("Two shops sell the same hat. Shop A charges 8 coins. Shop B charges 6 coins.",
         "A: Which shop is cheaper? B: How many coins do you save by choosing it?"),
    ]),
]

RUNGS = ["R1", "R2", "R3", "R4", "R5"]

# Flat trivial judge tables (identical for all three fixture judges).
BINARY_ROWS = [{"p2": 20}, {"p2": 40}, {"p2": 60}, {"p2": 80}, {"p2": 95}]
R3_ROWS = [{"p2": 10}, {"p2": 35}, {"p2": 80}, {"p2": 90}, {"p2": 95}]
TWO_PART_ROWS = [
    {"p0": 70, "p1": 20, "p2": 10},
    {"p0": 50, "p1": 30, "p2": 20},
    {"p0": 30, "p1": 35, "p2": 35},
    {"p0": 15, "p1": 30, "p2": 55},
    {"p0": 5, "p1": 20, "p2": 75},
]


def fixture_judges(rows):
    return [{"family": "Synthetic fixture panel (not real judge data)",
             "judge_id": "fixture-judge-%d" % n,
             "rows": [dict(r) for r in rows]} for n in (1, 2, 3)]


def dump(obj):
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build():
    presentation = {"domains": [], "form_id": FORM_ID, "purpose": "battery"}
    scoring = {"domains": {}, "form_id": FORM_ID,
               "panel_exceptions": [], "probe_forms": {}}
    for domain_id, title, aid, items in DOMAINS:
        pres_items, score_items = [], {}
        for rung, spec in zip(RUNGS, items):
            item_id = "FX-%s-%s" % (domain_id, rung)
            stimulus, prompt = spec[0], spec[1]
            if rung in ("R1", "R2"):
                options, correct = spec[2], spec[3]
                control = {"options": options, "type": "single_select"}
                kind, rows = "binary", BINARY_ROWS
                key = {"correct_index": correct, "key_text": options[correct]}
                components = [{"id": "key",
                               "observable_result": "Fixture: full credit not earned on a synthetic item.",
                               "practice_action": "Fixture: no practice action (synthetic item)."}]
            elif rung == "R3":
                control = {"type": "short_answer"}
                kind, rows = "binary", R3_ROWS
                key = {"key_spec": spec[2]}
                components = [{"id": "key",
                               "observable_result": "Fixture: full credit not earned on a synthetic item.",
                               "practice_action": "Fixture: no practice action (synthetic item)."}]
            else:
                control = {"fields": ["A", "B"], "type": "two_fields"}
                kind, rows = "two_part", TWO_PART_ROWS
                key = {}
                components = [
                    {"id": field,
                     "observable_result": "Fixture: full credit not earned on part %s of a synthetic item." % field,
                     "practice_action": "Fixture: no practice action (synthetic item)."}
                    for field in ("A", "B")]
            pres_items.append({
                "aid": aid, "control": control, "facet": FACET,
                "item_id": item_id, "prompt": prompt, "rung": rung,
                "stimulus": stimulus})
            score_items[item_id] = {
                "components": components, "judges": fixture_judges(rows),
                "key": key, "kind": kind,
                "source_candidate_id": "FIXTURE-%s-%s" % (domain_id, rung)}
        presentation["domains"].append(
            {"domain": domain_id, "items": pres_items, "title": title})
        scoring["domains"][domain_id] = {
            "facet": FACET, "items": score_items,
            "r3_descriptor": "Fixture R3 descriptor (synthetic — no construct measured)",
            "title": title}

    pres_text = dump(presentation)
    scoring_text = dump(scoring)

    # The advance notice is whatever the frozen engine honestly computes
    # from these tables — never written by hand.
    from src import score
    release = {"scoring_inputs": scoring, "presentation": presentation}
    models, order = score.build_domain_models(release)
    feasibility = score.screen_feasibility(models, order, score.ALPHA_DECISION)
    feas_text = dump(feasibility)

    manifest = {"files": {"presentation.json": sha(pres_text),
                          "scoring-inputs.json": sha(scoring_text),
                          "screen-feasibility.json": sha(feas_text)},
                "form_id": FORM_ID, "purpose": "battery", "version": VERSION}
    man_text = dump(manifest)

    texts = {"presentation.json": pres_text, "scoring-inputs.json": scoring_text,
             "screen-feasibility.json": feas_text, "manifest.json": man_text}
    sums_text = "".join("%s  %s\n" % (sha(texts[name]), name)
                        for name in sorted(texts))
    texts["SHA256SUMS.txt"] = sums_text

    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (OUT / name).write_text(text, encoding="utf-8")
    print("wrote %d files to %s" % (len(texts), OUT))
    print("any_witness: %s" % feasibility["any_witness"])
    print("advance_message: %r" % feasibility["advance_message"])
    for name in sorted(texts):
        print("  %s  %s" % (sha(texts[name]), name))


if __name__ == "__main__":
    build()
