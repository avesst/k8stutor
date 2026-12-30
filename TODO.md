# Notes and possible improvements

## Status

All 32 lessons exist, and their solutions pass `selftest`. Lessons 1-10 have been
worked through by a learner. From lesson 11 on, clarity and difficulty are not
yet reviewed.

## Next

- Work through lessons 11-32, and note every step where you had to guess, search
  the web or wonder what the point was.
- Lesson 21, step 2 asks which user id a ready-made Pod runs as. It has the same
  weakness that lesson 11 had: the interesting part is hidden. Look at other steps
  that begin with something the tutor has made (lessons 12, 14, 15, 17, 22, 23).

## Not covered yet

- Upgrades: Kubernetes versions, removed API versions, PodDisruptionBudgets and
  draining nodes safely. Agreed to do later.
- Ideas, not decided: TLS certificates with cert-manager, encrypted Secrets in git
  (SOPS), central logs (Loki), a shop part 6 that delivers the shop through GitOps.

## Smaller things

- Lesson 3's `hello.yaml` still has two TODO values to fill in, the kind of
  exercise the other lessons no longer use.
- Wrong solutions have been tried against the checks of lessons 11 (step 3), 17, 21,
  25 and 27-30. Not yet for 18, 26, 31 and the rest of the rewritten ones.
- The wrong-solution and fault tests were throwaway scripts. They could become part
  of `selftest`.
- Lessons pin the versions of what they install (Envoy Gateway, metrics-server, Flux,
  Gitea, Prometheus, podinfo). Check them now and then.

## Rules for exercises

- Order: see it work, read its manifest, write your own, use it in the shop.
- The learner produces or diagnoses something. Correcting a value that the text points
  out teaches nothing, and neither does searching for a string in some output.
- Don't hide the part that the step is about in a setup script. Put it in a file that
  the learner reads and applies.
- A question has exactly one defensible answer, and explains the words it uses.
- When an exercise changes, raise its `revision`, so that it counts as not done.
- Test on a separate cluster: `K8STUTOR_CLUSTER=k8stutor-test`. `selftest` resets lessons.
