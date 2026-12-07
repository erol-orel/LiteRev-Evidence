# The PICO gold standard

Every synthesis LiteRev writes (the brief, the recommended actions, the evidence tables) reads
the PICO fields extracted from each relevant article: population, intervention or exposure,
comparator, outcome, study design, key finding and its direction. `scripts/pico_gold_standard.py`
measures that extraction against people, blind, and says which kind of error it makes.

## What it measures

For each field of each article, the model's value against an annotator's:

- **agreement**: both wrote the same thing (content words overlapping at F1 0.5 or more for a
  text field, the same item for a design or a direction), or both said it is not reported;
- **omission**: the abstract reports the element, the model left it empty;
- **unsupported**: the model wrote an element the abstract does not report, an unjustified claim;
- **mismatch**: both wrote one, and they do not say the same thing.

Beside it: the agreement between annotators (Cohen's kappa on the design and the direction,
and on whether a text field is reported; the word overlap when both wrote one), which says how
hard the task is for people; and, when the sample is extracted a second time, the agreement
between two runs of the model, its variability.

## Running it

```bash
python3 scripts/pico_gold_standard.py sample --scenario usr-xxxx --out gold/pico-hpai --n 100
```

draws the sample ONCE, on the server (it reads the database). Drawing again after seeing a result
is how a validation stops being one, so the command refuses to overwrite a sample.

- **What is drawn.** The relevant subset (the gate every extraction reads), among the articles
  whose PICO was extracted from the abstract. The annotators read the abstract, and an
  extraction made from a full text would be judged against less than it read. Those extracted
  from a full text, and those not extracted yet, are counted in `sample.json`, not drawn.
- **Strata.** The draw is stratified by the extracted design, so that rare designs are seen at
  all. Each article carries its stratum's weight (population over sample), and the score gives
  the weighted figures, which estimate the relevant subset, beside the raw ones.
- **What is frozen.** The extraction as it stood goes into `extraction.json`, apart from what
  the annotators see, with the model, the provider and the prompt's hash.

```bash
python3 scripts/pico_gold_standard.py sheets --out gold/pico-hpai --annotators EO,CB
```

writes one workbook per annotator: the title and the abstract, the empty fields, the lists of
designs and directions as drop-downs, the instructions, and no model output. A sheet that may
hold work is never overwritten without `--force`. Two annotators at least, who do not compare
notes before both sheets are done.

```bash
python3 scripts/pico_gold_standard.py rerun --out gold/pico-hpai --go
```

is optional: the sample extracted again by the extraction's own call, with the provider in
force, for the run-to-run variability. One model call per article; without `--go` it only says
how many.

```bash
python3 scripts/pico_gold_standard.py score --out gold/pico-hpai
```

prints the table per annotator and writes `report.json`.

## Reading it

The `unsupported` rate is the one to watch first: it is the share of fields where the model
asserts what the article does not say, and every synthesis repeats it. `omission` loses
information without asserting anything false. A `mismatch` rate close to the annotators' own
disagreement on the same field is the task's difficulty, not the model's error.

The figures describe one model, one prompt and one provider (`extraction_config`): a change of
any of them, recorded beside the figures, calls for a new run on the same sample.

## The other validation sets

- `scripts/gold_standard.py`: the epidemiological parameter extraction, with a stratum the
  screen rejected, so that its recall ceiling is measured too.
- The search recall benchmark (`scripts/recall_benchmark.py`, on Cochrane reviews of the CLEF
  eHealth TAR collection) measures what the search and the ranking find.

## Tests

`tests/test_the_pico_gold_standard.py` pins the comparisons (not reported, omission,
unsupported, the reading of a design), Cohen's kappa, the stratified draw and its weights, the
blindness of the sheets, the whole score on filled sheets with a rerun, and the draw from the
real schema (the relevant subset only, abstract extractions only, frozen, drawn once).
