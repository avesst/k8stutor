from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, expect_label, fail, require, require_applied, require_pod_ready,
)

IMAGE = "nginx:1.27-alpine"

BROKEN_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: broken
spec:
  labels:
    app: broken
  containers:
    - name: web
      imge: nginx:1.27-alpine
      ports:
        containerPort: 80
"""


def check_pod(k, name, file):
    pod = require(k, "pod", name)
    require_applied(pod, file)
    expect_label(pod, "app", name)
    c = container(pod)
    if c["image"] != IMAGE:
        fail(f"Pod `{name}` runs image `{c['image']}`; it should run `{IMAGE}`.")
    if not any(p.get("containerPort") == 80 for p in c.get("ports") or []):
        fail(f"The container in Pod `{name}` does not list `containerPort: 80` under `ports`.")
    require_pod_ready(k, name)


def check_broken(k):
    check_pod(k, "broken", "broken.yaml")
    return "All three mistakes are fixed, and the Pod runs."


def check_page(k):
    check_pod(k, "page", "page.yaml")
    return "Pod `page` runs from a manifest you wrote yourself."


LESSON = Lesson(
    title="Anatomy of a manifest",
    summary="writing YAML from an empty file",
    namespace="manifests",
    files={"broken.yaml": BROKEN_YAML},
    steps=[
        Page(
            title="Four fields at the top",
            text="""
            In lesson @n:pods@ you filled in a manifest somebody else had written. This
            lesson is about writing one. You don't need to memorize it: you need the
            skeleton, and a way to look up the rest.

            Almost every manifest has the same four fields at the top:

            ```
            apiVersion: v1              # which API the kind belongs to
            kind: Pod                   # what it is
            metadata:                   # who it is: name, labels
              name: web
              labels:
                app: web
            spec:                       # what you want
              containers:
                - name: nginx
                  image: nginx:1.27-alpine
                  ports:
                    - containerPort: 80
            ```

            Only the content of `spec` differs much between kinds. (A few kinds have
            something else in its place: a ConfigMap has `data`.)

            YAML has two structures, and most mistakes come from mixing them up:

            - A **map** is `key: value` pairs. `metadata` is a map.
            - A **list** has a dash before each item. `containers` and `ports` are lists,
              because a Pod can have several of each.

            Indentation decides what belongs to what. Use two spaces per level, never
            tabs.
            """,
        ),
        Quiz(
            title="Look it up: list or map?",
            text="""
            `kubectl explain` is the manual page for manifests. Give it the path to a
            field:

            ```
            kubectl explain pod.spec
            kubectl explain pod.spec.containers
            ```

            The type is in angle brackets. `[]` in front of it means a list, so its items
            need dashes; `<Object>` or a plain name means a map.

            What type does `pod.spec.containers` have?
            """,
            answers=["[]Container", "<[]Container>"],
            hints=["Look at the line that starts with `FIELD:`."],
            explain="""
            A list of Container. The path skips the dashes: you write
            `pod.spec.containers.image`, whichever container it is.
            """,
        ),
        Quiz(
            title="Look it up: what must be there?",
            text="""
            `explain` marks fields you cannot leave out with `-required-`:

            ```
            kubectl explain pod.spec.containers | grep required
            ```

            Which field must every container have?
            """,
            answers=["name"],
            hints=["The field is the first word on the line."],
            explain="""
            `name`. In practice a container needs an `image` too: the API server rejects a
            Pod without one, although `explain` does not mark it.
            """,
        ),
        Quiz(
            title="Look it up: which apiVersion?",
            text="""
            A Pod is `v1`, but most kinds belong to a named API group, written
            `group/version`. `api-resources` lists every kind with its `apiVersion`:

            ```
            kubectl api-resources
            kubectl api-resources | grep -i deployments
            ```

            What do you write as `apiVersion` for a Deployment?
            """,
            answers=["apps/v1"],
            hints=["The APIVERSION column."],
        ),
        Quiz(
            title="Read the error",
            text="""
            `broken.yaml` in your workspace has three mistakes. Ask the API server to check
            it without creating anything:

            ```
            !cat broken.yaml
            kubectl apply --dry-run=server -f broken.yaml
            ```

            The message is long, but it names a field, such as
            `Container.spec.containers.ports`, and the type it wanted. Is `ports` supposed
            to be a list or a map?
            """,
            answers=["list", "a list"],
            hints=["It wanted the type `[]v1.ContainerPort`. What does `[]` mean?"],
            explain="""
            A list: `cannot unmarshal object into ... []v1.ContainerPort` means "you gave
            me a map, I need a list". The item is missing its dash.
            """,
        ),
        Task(
            title="Fix all three",
            text="""
            Fix `broken.yaml`, one error at a time. Run the dry run again after each
            change; fixing the first mistake reveals the others.

            ```
            !${EDITOR:-vi} broken.yaml
            kubectl apply --dry-run=server -f broken.yaml
            ```

            `unknown field "spec.x"` means that `x` is misspelled, or is in the wrong place.

            When the dry run passes, apply it for real. The Pod should have the label
            `app=broken`, run `nginx:1.27-alpine` and list container port 80.
            """,
            check=check_broken,
            solution="""
cat > broken.yaml <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: broken
  labels:
    app: broken
spec:
  containers:
    - name: web
      image: nginx:1.27-alpine
      ports:
        - containerPort: 80
EOF
kubectl apply -f broken.yaml
""",
            hints=[
                "The first one: `ports` is a list, so write `- containerPort: 80`.",
                "One unknown field is misspelled. The other is spelled correctly, but sits under the wrong parent.",
                "Labels describe what the object *is*, so they belong under `metadata`, next to `name`.",
            ],
        ),
        Task(
            title="From an empty file",
            text="""
            Now without a starter. Write `page.yaml`: a Pod named `page` with

            - the label `app=page`,
            - one container running `nginx:1.27-alpine`,
            - container port 80 listed.

            ```
            !${EDITOR:-vi} page.yaml
            kubectl apply --dry-run=server -f page.yaml
            kubectl apply -f page.yaml
            ```

            Try it without looking back. When you are stuck, ask `kubectl explain` first.
            The hints give you one block at a time.
            """,
            check=check_page,
            solution="""
cat > page.yaml <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: page
  labels:
    app: page
spec:
  containers:
    - name: nginx
      image: nginx:1.27-alpine
      ports:
        - containerPort: 80
EOF
kubectl apply -f page.yaml
""",
            hints=[
                "Start with the four top-level fields: `apiVersion`, `kind`, `metadata`, `spec`.",
                "`metadata` holds `name: page` and a map `labels` with `app: page` in it.",
                "`spec` holds a list `containers`. Its one item starts with `- name:`, and `image` lines up with `name`.",
                "`ports` lines up with `image`, and is a list too: `- containerPort: 80`.",
            ],
        ),
        Page(
            title="How this connects",
            text="""
            Bigger manifests are built from pieces you already know. This is a Deployment,
            which you meet in lesson @n:deployments@:

            ```
            apiVersion: apps/v1
            kind: Deployment
            metadata:
              name: page
            spec:
              replicas: 2
              selector:
                matchLabels:
                  app: page
              template:             # from here on: the Pod you just wrote,
                metadata:           # without apiVersion, kind and name
                  labels:
                    app: page
                spec:
                  containers:
                    - name: nginx
                      image: nginx:1.27-alpine
                      ports:
                        - containerPort: 80
            ```

            The working method is the same for every kind:

            1. Write the four top-level fields.
            2. Find the fields of `spec` with `kubectl explain <kind>.spec`.
            3. Check with `kubectl apply --dry-run=server -f <file>`, and read the error.
            4. Apply.
            """,
        ),
        Quiz(
            title="Recall: where labels go",
            text="""
            Under which of the four top-level fields do an object's labels go?
            """,
            answers=["metadata"],
            explain="""
            `metadata`: they say what the object is, not what you want it to do.
            """,
        ),
        Quiz(
            title="Recall: check without creating",
            text="""
            Which option makes `kubectl apply` ask the API server to check a manifest
            without creating anything?
            """,
            answers=["--dry-run=server", "dry-run=server", "--dry-run", "dry-run", "dry run", "--dry-run server"],
            explain="""
            `--dry-run=server`. The variant `--dry-run=client` stays on your machine and
            finds fewer mistakes.
            """,
        ),
    ],
)
