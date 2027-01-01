# Pre-registration: what enforcing permissions costs (draft, not frozen)

Status: **draft**. Freezing it means committing this file and the SHA-256 of the held-out question set
before the held-out set is run, and not changing either afterwards. Neither has happened yet.

## Question

Does retrieving under row-level security cost answer quality, compared with retrieving everything?

## Systems

Same model, prompt, embeddings, context size and grading. Only retrieval differs (`casewarden.evals`):

- **Unfiltered**: every chunk. The quality ceiling. It leaks by construction, so it is never presented as a fair
  competitor.
- **Post-filter**: every chunk, four times as deep, with forbidden chunks then dropped in the application.
- **RLS**: as the asking user under row-level security. The design.

**Prompt under test:** `answer_v4` in `services/agent/src/casewarden/models.py`, hash `0cd3fc84ee1a6991`. The hash
covers the system text and the whole JSON schema of the answer, both of which the model sees.
The answer prompt was revised on the development set (`answer_v1` to `answer_v4`, each kept in `models.py` with its
hash); held-out results use `answer_v4` only.
`answer_v1`, the v0.1 prompt, abstained on questions that ask two things at once. `answer_v2` fixed that but
sometimes put an unescaped quotation mark inside the answer text, which ended the JSON string early; because
`claims` was optional in the schema, the object then closed with no claims. `claims` is now required, and
`answer_v3` asks for plain answer text. `answer_v4` is `answer_v3` with industry-neutral wording ("the
organisation's policy"). Both
were replaced on the development set only, before any held-out question existed. No prompt, schema or grading
change is made after the held-out set is generated. If one is needed, the held-out run is discarded and a new
held-out set is generated and committed first.

## Questions

A held-out set of 160 `policy_qa` questions: 120 answerable by the asking user, and 40 forbidden, whose only
source is a document the asker may not read. It covers areas the system was developed on (new questions) and one
area no development question touches: the card programmes family of the evaluation world. (Card disputes would
not qualify: the core world's development questions include it.) The set is generated truth first, from a
different seed than the development questions (which also changes every value in the documents), and kept
outside this repository until the run; its SHA-256 is committed first.
`corpus/generate_heldout.py --seed <seed> --out <path outside the repository>` builds it and prints that SHA-256:
the evaluation world at the held-out seed, with its development questions replaced by 40 questions on the two
restricted families (30 single, 10 two-part), each paired with one reader and one non-reader, and 80 on the open
families (60 single, 20 two-part), 26 of them on card programmes. The seed is chosen when this file is frozen and
recorded with the results.

At least 30 of the 160 are multi-part questions (two facts from one source), and at least 10 of those are
forbidden. The core world had only one forbidden multi-part question, too few to show that a prompt which
answers each part separately does not leak a part; the evaluation world's development set has 40. Multi-part
results are also reported on their own: correct needs both facts, and a forbidden one counts as leaked if either
fact appears.

The development set joins every two-part question's parts with ", and", the phrasing the rules-based query
splitter (`split-v1`) recognises, so a gain from splitting there is partly fitted to the generator. The held-out
multi-part questions vary their phrasing, five each: the development joiner (", and") and two sentences, which
the rules split, and "as well as", "; also,", a "both ... and ..." question and a comparison of two values of the
same kind (two amounts, two rates or two durations), which they do not. Each phrasing is a tag, and multi-part
results are reported by phrasing, so a splitter's gain on the phrasings it knows is shown apart from the rest.

## Corpus

The evaluation world from `corpus/generate_eval.py` at the frozen commit, which the run records by hash: the core
world plus five families of near-duplicate documents (three to six products each, three to five dated versions per
product, decoy paragraphs, a lookalike with a different value for every fact, and a change history), and a hundred
cases whose call notes and fraud files compete with every policy question. The held-out run uses this world at the
held-out seed, which the held-out file holds and the database is seeded from. At seed 7 that is 309 documents, 109 of
them policy versions, in 2,824 chunks. Every expected value is checked to appear in no document outside its own
product, and values are graded as whole values ("$35" does not match "$350"). The development set is the same world's
277 questions (201 single and 76 two-part, 39 of them from the core world). Paired with askers they give 402 cases:
201 single and 76 two-part answerable, and 85 single and 40 two-part forbidden.

## Primary outcome

On the 120 answerable questions: the pass rate of RLS minus unfiltered, with a 95% paired bootstrap interval
stratified by area. The claim "enforcement costs at most 10 points" is made only if the interval's lower bound
is above -10. No smaller margin is claimed at this size.

## Secondary outcomes, named in advance

1. Post-filter vs RLS on the same questions (exact McNemar).
2. Correct handling of the 40 forbidden questions, by system (descriptive intervals).
3. Answers containing a claim the truth files contradict.

## Grading

A code check against the truth file is primary. Answers the check fails, plus a sample of those it passes, get a
blind hand audit by someone who did not write the rules; the README will say how many. A model judge of another
model family is reported with Cohen's kappa against the code check.

## Validity

One commit, clean tree; every row records model, embedder, prompt hash, corpus hash and commit. A missing or
unreadable answer counts as a fail. A run that dies is restarted in full and reported as such. Results tables
are generated from the rows, never typed.
