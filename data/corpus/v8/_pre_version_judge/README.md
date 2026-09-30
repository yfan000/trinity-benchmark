# Grades collected BEFORE the judge was shown a version block (pre 2026-09-28)

`judge/grade.py:render_catalog` now prepends an `application/version/documentation` block.
On Input preparation `grading_key` returns {}, so before this change the judge saw NOTHING
about the environment on the one subtask where `no_invented_keywords` is fatal and
judge-decided. It marked answers against whichever release its pre-training favoured.

These files are the promptfix A/B as originally measured (control v8richIP vs v8promptfixIP,
r31, k=3). They remain valid FOR THAT COMPARISON -- both arms were judged the same way.
They are NOT comparable with anything judged after the change. Do not mix them.
