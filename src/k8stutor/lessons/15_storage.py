from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, containers, fail, pod_spec, require, require_pod_ready
from k8stutor.shop import write_file


def check_notes(k):
    pod = require(k, "pod", "notes")
    if not any("emptyDir" in v for v in pod_spec(pod).get("volumes", [])):
        fail("Pod `notes` has no `emptyDir` volume.")
    names = [c["name"] for c in containers(pod)]
    if sorted(names) != ["reader", "writer"]:
        fail(f"Pod `notes` has the containers {names}; it should have `writer` and `reader`.")
    require_pod_ready(k, "notes")
    if not k.logs("notes", container="reader").strip():
        fail("The log of container `reader` is empty. Do both containers mount the same volume, and do they use the same file in it?")
    return "The dates that `writer` writes come out of `reader`'s log."


def token(k):
    rc, out = k.exec("shared", "cat", "/usr/share/nginx/html/index.html", container="web")
    return [out.strip()] if rc == 0 else []


def check_pvc(k):
    pvc = require(k, "pvc", "data", what="PersistentVolumeClaim")
    size = dig(pvc, "spec.resources.requests.storage")
    if size != "1Gi":
        fail(f"PVC `data` requests `{size}`; it should request `1Gi`.")
    modes = dig(pvc, "spec.accessModes", [])
    if modes != ["ReadWriteOnce"]:
        fail(f"PVC `data` has access modes {modes}; use `ReadWriteOnce`.")
    return f"PVC `data` exists and is {dig(pvc, 'status.phase')}."


def pvc_phase(k):
    pvc = k.get("pvc", "data")
    return [dig(pvc, "status.phase")] if pvc else []


def check_db(k):
    pod = require(k, "pod", "db")
    claims = [dig(v, "persistentVolumeClaim.claimName") for v in pod_spec(pod).get("volumes", [])]
    if "data" not in claims:
        fail("Pod `db` does not use PVC `data`. The volume needs `persistentVolumeClaim` with `claimName: data`.")
    require_pod_ready(k, "db")
    pvc = require(k, "pvc", "data")
    if dig(pvc, "status.phase") != "Bound":
        fail(f"PVC `data` is {dig(pvc, 'status.phase')}, not Bound yet.")
    return f"PVC `data` is now Bound to PersistentVolume `{dig(pvc, 'spec.volumeName')}`."


def check_survived(k):
    pod = require(k, "pod", "db")
    marker = k.get("configmap", "db-original")
    old_uid = dig(marker, "data.uid") if marker else None
    if old_uid and pod["metadata"]["uid"] == old_uid:
        fail("This is still the original `db` Pod. Write the file, then delete the Pod and apply `db.yaml` again.")
    require_pod_ready(k, "db")
    rc, out = k.exec("db", "cat", "/data/notes.txt")
    if rc != 0:
        fail("`/data/notes.txt` does not exist in the new Pod. Write it before deleting the Pod (into `/data`, the mounted volume).")
    if "survives" not in out:
        fail(f"`/data/notes.txt` contains `{out[:60]}`; it should contain the word `survives`.")
    return "The new Pod found the file on the same volume."


def check_archive(k):
    pvc = require(k, "pvc", "archive")
    if dig(pvc, "status.phase") != "Bound":
        fail(f"PVC `archive` is {dig(pvc, 'status.phase')}, with StorageClass `{dig(pvc, 'spec.storageClassName')}`.")
    require_pod_ready(k, "archiver")
    return "The claim is bound, and the Pod that waited for it runs."


def reclaim(k):
    pvc = k.get("pvc", "data")
    pv = k.get("pv", dig(pvc, "spec.volumeName", "-"), ns=None) if pvc else None
    return [dig(pv, "spec.persistentVolumeReclaimPolicy")] if pv else ["Delete"]


SHARED = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: shared
spec:
  volumes:
    - name: html
      emptyDir: {}
  containers:
    - name: writer
      image: busybox:1.37
      command: ["sh", "-c", "echo token-$RANDOM > /out/index.html; sleep infinity"]
      volumeMounts:
        - name: html
          mountPath: /out
    - name: web
      image: nginx:1.27-alpine
      volumeMounts:
        - name: html
          mountPath: /usr/share/nginx/html
EOF
kubectl wait --for=condition=Ready pod/shared --timeout=120s >/dev/null
"""

PVC_YAML = """
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: data
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
"""

DB_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: db
spec:
  volumes:
    - name: storage
      persistentVolumeClaim:
        claimName: data
  containers:
    - name: db
      image: busybox:1.37
      command: ["sleep", "infinity"]
      volumeMounts:
        - name: storage
          mountPath: /data
"""

NOTES_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: notes
spec:
  volumes:
    - name: scratch
      emptyDir: {}
  containers:
    - name: writer
      image: busybox:1.37
      command: ["sh", "-c", "while :; do date >> /log/dates.txt; sleep 2; done"]
      volumeMounts:
        - name: scratch
          mountPath: /log
    - name: reader
      image: busybox:1.37
      command: ["sh", "-c", "touch /in/dates.txt; tail -f /in/dates.txt"]
      volumeMounts:
        - name: scratch
          mountPath: /in
"""

STUCK = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: archive
spec:
  storageClassName: fast
  accessModes: [ReadWriteOnce]
  resources:
    requests: {storage: 1Gi}
---
apiVersion: v1
kind: Pod
metadata:
  name: archiver
spec:
  volumes:
    - name: archive
      persistentVolumeClaim: {claimName: archive}
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      volumeMounts:
        - {name: archive, mountPath: /archive}
EOF
"""

LESSON = Lesson(
    title="Volumes and persistent storage",
    summary="emptyDir, PersistentVolumeClaims and StorageClasses",
    namespace="storage",
    revision=2,
    steps=[
        Page(
            title="Container filesystems are disposable",
            text="""
            A container's root filesystem is an overlayfs: read-only image layers plus a
            writable upper layer. That upper layer is thrown away when the container is
            replaced. A restart after a crash, a new Pod from a rollout, or a drain all
            start from a clean image.

            **Volumes** are extra mounts in the Pod spec, like entries in `/etc/fstab`.
            Two parts are involved:

            - `spec.volumes`: what the storage is (an `emptyDir`, a ConfigMap as in
              lesson @n:config@, a PersistentVolumeClaim, ...).
            - `containers[].volumeMounts`: where each container mounts it.

            An **emptyDir** is an empty directory created when the Pod starts and
            deleted when the Pod goes away. It survives container restarts, and all
            containers in the Pod can share it. Use it for scratch space and to pass
            files between containers.

            ```diagram
            ┌─ Pod shared ───────────────────────────────┐
            │  ┌──────────────┐      ┌──────────────┐    │
            │  │ writer       │      │ web (nginx)  │    │
            │  │ writes the   │      │ serves the   │    │
            │  │ index.html   │      │ index.html   │    │
            │  └──────┬───────┘      └──────┬───────┘    │
            │         │ volumeMount         │            │
            │         ▼                     ▼            │
            │  ┌──────────────────────────────────────┐  │
            │  │ emptyDir "html": created with the    │  │
            │  │ Pod, deleted with the Pod            │  │
            │  └──────────────────────────────────────┘  │
            └────────────────────────────────────────────┘
            ```
            """,
        ),
        Quiz(
            title="See one work",
            setup=SHARED,
            text="""
            Pod `shared` has two containers and one emptyDir. This is its `spec`, shortened:

            ```
            volumes:                                  # belongs to the Pod
              - name: html
                emptyDir: {}
            containers:
              - name: writer
                volumeMounts:
                  - name: html                        # the same name ...
                    mountPath: /out
              - name: web
                volumeMounts:
                  - name: html                        # ... in both containers
                    mountPath: /usr/share/nginx/html  # but another path
            ```

            `writer` wrote a random token to `/out/index.html`. Read it through the other
            container, which never wrote it (`-c` picks a container):

            ```
            kubectl exec shared -c web -- cat /usr/share/nginx/html/index.html
            ```

            What does the file contain?
            """,
            answers=token,
            hints=["It looks like `token-12345`."],
            explain="""
            On the node, an emptyDir is just a directory under
            `/var/lib/kubelet/pods/<pod-uid>/volumes/`, mounted into both containers. Delete
            the Pod and the directory, with the token, is gone.
            """,
        ),
        Task(
            title="Write a Pod with two containers",
            text="""
            Write `notes.yaml`: a Pod `notes` with two `busybox:1.37` containers that share a
            directory.

            - `writer` appends the date to a file every other second:
              `while :; do date >> /log/dates.txt; sleep 2; done`
            - `reader` sees the same file under `/in`, and prints it to its own log:
              `touch /in/dates.txt; tail -f /in/dates.txt`

            Both are shell commands, so run them with `sh -c`. When it works, the dates
            appear in `kubectl logs notes -c reader`.

            This is a common pattern: a **sidecar** that does something with files that the
            main program writes.
            """,
            check=check_notes,
            solution=write_file("notes.yaml", NOTES_YAML) + "kubectl apply -f notes.yaml\nkubectl wait --for=condition=Ready pod/notes --timeout=90s\nsleep 3",
            hints=[
                "Start from the outline of `shared` in the previous step. Only names, paths and commands differ.",
                "`command: [\"sh\", \"-c\", \"while :; do date >> /log/dates.txt; sleep 2; done\"]`",
                "`containers` is a list, so each container starts with `- name:`.",
            ],
        ),
        Page(
            title="PersistentVolumes, claims and classes",
            text="""
            For data that must outlive a Pod, Kubernetes splits storage into three
            objects. LVM is a good analogy:

            - **StorageClass**: a kind of storage and how to create it (the volume
              group plus a provisioning policy). Your kind cluster has one, `standard`,
              backed by the `local-path` provisioner, which creates directories on the
              node's disk.
            - **PersistentVolume (PV)**: one actual piece of storage (a logical volume).
              Cluster-scoped. It is usually created automatically.
            - **PersistentVolumeClaim (PVC)**: a namespaced request: "I need 1Gi,
              read-write, from class X". Pods refer to claims, never directly to PVs.

            ```diagram
             namespace storage        │ cluster-scoped
                                      │
             Pod db ──▶ PVC data ─────┼─ bound 1:1 ─▶ PV pvc-…
                        "1Gi, RWO,    │               a directory on
                         class        │               the node's disk
                         standard"    │                      ▲
                                      │                      │ creates
                                      │         StorageClass standard
                                      │         provisioner local-path
            ```

            When a PVC appears, the class's provisioner creates a matching PV and
            **binds** the two together, one to one. Try:

            ```
            kubectl get storageclass
            ```
            """,
        ),
        Task(
            title="Claim some storage",
            text="""
            Write `pvc.yaml`: a PersistentVolumeClaim named `data` that asks for `1Gi`, to be
            mounted read-write by one node at a time. Apply it.

            You haven't seen one of these yet, so let the API tell you what it needs:

            ```
            kubectl explain pvc
            kubectl explain pvc.spec
            kubectl explain pvc.spec.resources
            ```

            You don't have to name a StorageClass. Then the cluster's default one is used.
            """,
            check=check_pvc,
            solution=write_file("pvc.yaml", PVC_YAML) + "kubectl apply -f pvc.yaml",
            hints=[
                "The top of `kubectl explain pvc` gives you `apiVersion` (VERSION) and `kind` (KIND).",
                "In `spec` you need `accessModes`, a list, and `resources.requests.storage`. It is the same `requests` as for CPU and memory.",
                "The access mode is `ReadWriteOnce`.",
            ],
        ),
        Quiz(
            title="Waiting for a consumer",
            text="""
            Look at the claim's STATUS, and at its events:

            ```
            kubectl get pvc data
            kubectl describe pvc data
            ```

            What is the status of PVC `data`?
            """,
            answers=pvc_phase,
            hints=["The STATUS column of `kubectl get pvc`."],
            explain="""
            `Pending`, and that is expected. The `standard` class has
            `volumeBindingMode: WaitForFirstConsumer`. Local disks exist on only one
            node, so the provisioner waits until a Pod uses the claim and the scheduler
            has picked a node. Then it creates the volume on that node.
            """,
        ),
        Task(
            title="Use the claim",
            text="""
            Write `db.yaml`: a Pod `db` with one `busybox:1.37` container that runs
            `sleep infinity`, and has the storage of your claim `data` mounted at `/data`.

            Apply it, and watch the claim become `Bound` and a PV appear:

            ```
            kubectl apply -f db.yaml
            kubectl get pvc,pv
            ```
            """,
            check=check_db,
            solution=write_file("db.yaml", DB_YAML) + "kubectl apply -f db.yaml\nkubectl wait --for=condition=Ready pod/db --timeout=90s",
            hints=[
                "The same two halves as before: `volumes` and `volumeMounts`. Only the kind of volume is new.",
                "`kubectl explain pod.spec.volumes.persistentVolumeClaim`",
            ],
        ),
        Quiz(
            title="Predict: delete the Pod",
            text="""
            Before the next step: you will write a file to the claimed volume, delete
            the Pod and create it again with the same claim. Will the file still be
            there? (yes or no)
            """,
            answers=["yes", "y"],
            explain="""
            Yes. The Pod only refers to the claim; it does not own it. Deleting the Pod
            leaves the claim and its volume alone.
            """,
        ),
        Task(
            title="Data that survives the Pod",
            text="""
            Write a file to the volume, destroy the Pod, create it again, and confirm
            the file is still there:

            ```
            kubectl exec db -- sh -c 'echo "this survives" > /data/notes.txt'
            kubectl delete pod db
            kubectl apply -f db.yaml
            kubectl exec db -- cat /data/notes.txt
            ```

            On the node, the data lives in a plain directory:

            ```
            !docker exec $(kubectl get pod db -o jsonpath='{.spec.nodeName}') ls /var/local-path-provisioner
            ```
            """,
            setup="""
uid=$(kubectl get pod db -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
kubectl create configmap db-original --from-literal=uid="$uid" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
""",
            check=check_survived,
            solution="""
kubectl wait --for=condition=Ready pod/db --timeout=90s
kubectl exec db -- sh -c 'echo "this survives" > /data/notes.txt'
kubectl delete pod db --wait=true
kubectl apply -f db.yaml
kubectl wait --for=condition=Ready pod/db --timeout=90s
""",
            hints=[
                "Write into `/data`, which is the mounted volume, not into `/tmp` or `/`.",
                "After `kubectl delete pod db`, recreate it with `kubectl apply -f db.yaml`.",
            ],
        ),
        Quiz(
            title="What happens when the claim goes away?",
            text="""
            ```
            kubectl get pv
            ```

            Every PV has a **reclaim policy** that says what happens to the data when its
            PVC is deleted. What is the RECLAIM POLICY of your volume?
            """,
            answers=reclaim,
            hints=["The RECLAIM POLICY column."],
            explain="""
            `Delete`: delete the PVC and the PV and its data are deleted too. With
            `Retain`, the PV and data stay behind (status `Released`) for an admin to
            recover by hand. For important data, use a StorageClass with
            `reclaimPolicy: Retain`, and keep backups either way.

            Also note: with local-path storage, the data is tied to one node. If that
            node dies, the data is gone. Networked storage (Ceph, NFS, cloud disks) can
            follow a Pod to another node.
            """,
        ),
        Quiz(
            title="A claim that never binds",
            setup=STUCK,
            text="""
            A new Pod, `archiver`, stays `Pending`. Unlike your claim `data`, its claim
            `archive` has a Pod that waits for it, so it should have been bound by now.

            Find out what the claim asks for that this cluster doesn't have. Answer with its
            name.
            """,
            answers=["fast", "storageclass fast", "fast storageclass"],
            hints=[
                "`kubectl describe pvc archive`, and read the Events.",
                "Compare with `kubectl get storageclass`.",
            ],
            explain="""
            The StorageClass `fast` doesn't exist, so no provisioner feels responsible and
            nothing happens. It is a typical fault when a manifest moves from one cluster to
            another.
            """,
        ),
        Task(
            title="Get it bound",
            text="""
            Make Pod `archiver` run, with a claim `archive` that this cluster can satisfy.

            The class of a claim can't be changed afterwards. The claim is empty, so here you
            can delete it and create a new one. (With data in it, you would have to copy the
            data first.)
            """,
            check=check_archive,
            solution="""
kubectl get pvc archive -o yaml | sed 's/storageClassName: fast/storageClassName: standard/; /uid:/d; /resourceVersion:/d' > archive.yaml
kubectl delete pvc archive --wait=false
kubectl delete pod archiver --force --grace-period=0 2>/dev/null || true
kubectl wait --for=delete pvc/archive --timeout=60s
kubectl apply -f archive.yaml
kubectl apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: archiver
spec:
  volumes:
    - name: archive
      persistentVolumeClaim: {claimName: archive}
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      volumeMounts:
        - {name: archive, mountPath: /archive}
EOF
kubectl wait --for=condition=Ready pod/archiver --timeout=90s
""",
            hints=[
                "Your `pvc.yaml` is nearly the claim you need. Only the name differs.",
                "If `kubectl delete pvc archive` hangs, the Pod still uses the claim. Save the Pod with `kubectl get pod archiver -o yaml > archiver.yaml`, delete it, and apply it again afterwards.",
            ],
        ),
        Page(
            title="How this connects",
            text="""
            Storage is a chain of **refers to** links, with a controller filling in
            the end of it:

            ```diagram
             Pod ──refers to──▶ PersistentVolumeClaim data ──bound to──▶ PersistentVolume pvc-1a2b
                                          │                                    ▲
                                          └── names a StorageClass ──▶ provisioner creates it
            ```

            The claim is your request ("1 Gi, ReadWriteOnce"); the volume is the
            actual disk. Neither is owned by the Pod, which is why the data survived
            when you deleted the Pod. With `WaitForFirstConsumer` the claim waits for
            a Pod, so the volume is created on the node where that Pod is scheduled.
            """,
        ),
        Quiz(
            title="Recall: binding",
            text="""
            A Pod names a PersistentVolumeClaim. Which kind of object is the claim bound
            to?
            """,
            answers=["persistentvolume", "pv", "persistent volume", "a persistentvolume", "a pv"],
            explain="""
            A PersistentVolume, created by the StorageClass's provisioner in this
            cluster.
            """,
        ),
        Quiz(
            title="Recall: making disks",
            text="""
            Which kind of object tells Kubernetes how to create new volumes on demand?
            """,
            answers=["storageclass", "storage class", "sc"],
            explain="""
            The StorageClass names a provisioner and its parameters.
            """,
        ),
    ],
)
