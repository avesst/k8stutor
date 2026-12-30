# k8stutor

An interactive Kubernetes course in the terminal, geared towards Linux system
administrators. Its 32 lessons run from Pods to GitOps, monitoring and repairing
a broken control plane. You work on a real cluster on your own machine, and the tutor
checks each task against it.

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

```
uv tool install k8stutor
```

## Use

```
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

```
uv run k8stutor             # run from a checkout
uv run k8stutor selftest    # run every lesson's solution against the cluster
```

`selftest` resets the lessons it runs, so set `K8STUTOR_CLUSTER` to another name
and create that cluster first if you want to keep your own.

## License

[0BSD](LICENSE)
