# k8stutor

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white)](pyproject.toml)
[![Runs on kind](https://img.shields.io/badge/runs%20on-kind-326ce5?logo=kubernetes&logoColor=white)](https://kind.sigs.k8s.io/)
[![License: 0BSD](https://img.shields.io/badge/license-0BSD-green)](LICENSE)

**Kubernetes for Linux system administrators: learn it in your terminal, on a real
cluster, by running it, breaking it and repairing it.**

k8stutor is an interactive course geared towards Linux system administrators. It assumes
that you know your way around a Linux server, but not Kubernetes, and explains new ideas
through familiar ones such as systemd, cgroups and sudoers.

Its 32 lessons and 295 exercises run from Pods to GitOps, monitoring and repairing a
broken control plane. You work on a cluster on your own machine, and the tutor checks
each task against it.

![The dashboard: lessons grouped by topic, with progress for each](docs/images/dashboard.svg)

## What you get

- **Checks against the cluster.** The tutor inspects the objects you made and tells
  you what is wrong with them. Stuck? Ask for a hint, or show the solution.
- **Claude at hand.** Press `?` to ask a question about the current step. Claude gets
  the lesson so far, your last command's output and the result of your last check, and
  explains without giving the answer away. Needs [Claude Code](https://claude.com/claude-code).
- **A live view.** Nodes, Pods and workloads update beside the lesson while you work.
- **An application of your own.** Across five lessons you build a small shop from
  empty files: a web front, an API, a database with backups, and a firewall.
- **Faults to find.** Bad images, broken nodes and a final challenge with four
  faults in one app.
- **Recall.** You predict what a command will do before you run it, and warm-ups
  bring back questions from earlier lessons.
- **A concept map.** It shows how the objects own, select and refer to each other,
  coloured by what you have learned so far.

![A lesson: a prediction question, answered, with the explanation](docs/images/lesson.svg)

<details>
<summary>Show the concept map</summary>

![The concept map: Kubernetes objects and the links between them](docs/images/concept-map.svg)

</details>

## The course

| Section | Lessons |
| --- | --- |
| Foundations | 1. The big picture<br>2. Cluster anatomy<br>3. Pods<br>4. Anatomy of a manifest<br>5. Labels, selectors and namespaces |
| Running applications | 6. Deployments and ReplicaSets<br>7. Rolling updates and rollbacks<br>8. **The shop, part 1: a web front** |
| Networking and configuration | 9. Services and DNS<br>10. **The shop, part 2: finding each other**<br>11. ConfigMaps and Secrets<br>12. Health probes<br>13. **The shop, part 3: settings and health** |
| Resources, storage and data | 14. Requests, limits and QoS<br>15. Volumes and persistent storage<br>16. Jobs and CronJobs<br>17. StatefulSets<br>18. **The shop, part 4: a database** |
| Control and security | 19. Scheduling, taints and DaemonSets<br>20. ServiceAccounts and RBAC<br>21. Pod security<br>22. NetworkPolicy<br>23. Getting traffic in: Ingress and Gateway API<br>24. **The shop, part 5: open to the world** |
| Packaging and delivery | 25. Kustomize<br>26. Helm<br>27. Custom resources and operators<br>28. GitOps with Flux |
| Running a cluster | 29. Metrics and autoscaling<br>30. Monitoring with Prometheus<br>31. Broken nodes and control plane |
| Final challenge | 32. Troubleshooting challenge |

## Requirements

- Linux and Python 3.12 or later
- [Docker](https://docs.docker.com/engine/install/)
- [kind](https://kind.sigs.k8s.io/docs/user/quick-start/#installation)
- [kubectl](https://kubernetes.io/docs/tasks/tools/)
- For the lesson on Helm: [Helm](https://helm.sh/docs/intro/install/)
- For the lesson on GitOps: git
- Optional: [Claude Code](https://claude.com/claude-code), to ask questions about
  the current step. The question is sent to Claude along with the step's context
  and the output of your last command.

## Install

With [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv tool install git+https://github.com/avesst/k8stutor
```

## Use

```sh
k8stutor
```

Press `u` on the dashboard to create the cluster (one control plane and two
workers), then Enter to open a lesson. The footer lists the available keys.

| Command | Purpose |
| --- | --- |
| `k8stutor` | Start the tutor |
| `k8stutor shell` | Open a shell in the current lesson's workspace |
| `k8stutor status` | Show the current lesson and step |
| `k8stutor cluster up\|down\|status` | Create, delete or inspect the cluster |

### Using your own terminal

You can run commands inside the tutor, or press `s` in a lesson to open a shell.
To work in a separate terminal window, run `k8stutor shell` there. It starts your
shell in the current lesson's workspace, where its manifests are, with `kubectl`
pointed at the tutor's cluster. Exit it and run it again when you change lessons.

## Files

Progress, lesson files and the cluster's kubeconfig are in
`~/.local/state/k8stutor/` (or under `$XDG_STATE_HOME`). The tutor does not touch
your `~/.kube/config`.

To remove everything, run `k8stutor cluster down`, delete that directory, and run
`uv tool uninstall k8stutor`.

## Development

```sh
uv run k8stutor             # run from a checkout
uv run k8stutor selftest    # run every lesson's solution against the cluster
```

`selftest` resets the lessons it runs, so set `K8STUTOR_CLUSTER` to another name
and create that cluster first if you want to keep your own.

## License

[0BSD](LICENSE)
