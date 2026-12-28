from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, containers, fail, pod_spec, require, require_pod_ready


def check_shared(k):
    pod = require(k, "pod", "shared")
    vols = {v["name"]: v for v in pod_spec(pod).get("volumes", [])}
    empty = [n for n, v in vols.items() if "emptyDir" in v]
    if not empty:
        fail("Pod `shared` has no `emptyDir` volume.")
    for c in containers(pod):
        mounts = [m["name"] for m in c.get("volumeMounts", []) if m["name"] in empty]
        if not mounts:
            fail(f"Container `{c['name']}` does not mount the emptyDir volume. Did you fill in its `volumeMounts`?")
    require_pod_ready(k, "shared")
    rc, out = k.exec("shared", "cat", "/usr/share/nginx/html/index.html", container="web")
    if rc != 0 or not out.startswith("token-"):
        fail(f"nginx cannot see the writer's file yet: {out[:120]}. Check that both containers mount the same volume, at the paths in the comments.")
    return "Both containers see the same directory."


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
        fail("Pod `db` does not use PVC `data`. Set `claimName: data` in `db.yaml`.")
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


def reclaim(k):
    pvc = k.get("pvc", "data")
    pv = k.get("pv", dig(pvc, "spec.volumeName", "-"), ns=None) if pvc else None
    return [dig(pv, "spec.persistentVolumeReclaimPolicy")] if pv else ["Delete"]


SHARED_YAML = """
# Two containers, one emptyDir volume. Fill in the TODOs, then: kubectl apply -f shared.yaml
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
      command: ["sh", "-c", "echo token-$RANDOM > /out/index.html; sleep 3600"]
      volumeMounts:
        - name: TODO                    # the volume's name
          mountPath: /out
    - name: web
      image: nginx:1.27-alpine
      volumeMounts:
        - name: TODO                    # the same volume
          mountPath: /usr/share/nginx/html
"""

PVC_YAML = """
# Fill in the TODOs, then: kubectl apply -f pvc.yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: data
spec:
  accessModes:
    - TODO              # ReadWriteOnce: mounted read-write by one node at a time
  resources:
    requests:
      storage: TODO     # 1Gi
  # No storageClassName: the cluster's default class ("standard") is used.
"""

DB_YAML = """
# Fill in the TODO, then: kubectl apply -f db.yaml
apiVersion: v1
kind: Pod
metadata:
  name: db
spec:
  volumes:
    - name: storage
      persistentVolumeClaim:
        claimName: TODO       # the PVC you created
  containers:
    - name: db
      image: busybox:1.37
      command: ["sleep", "3600"]
      volumeMounts:
        - name: storage
          mountPath: /data
"""

LESSON = Lesson(
    title="Volumes and persistent storage",
    summary="emptyDir, PersistentVolumeClaims and StorageClasses",
    namespace="storage",
    files={"shared.yaml": SHARED_YAML, "pvc.yaml": PVC_YAML, "db.yaml": DB_YAML},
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
        Task(
            title="Share a directory between containers",
            text="""
            In `shared.yaml`, a `writer` container writes a random token into
            `index.html`, and an nginx container should serve it. Both mount the same
            emptyDir, but the mount names are missing. Fill them in and apply:

            ```
            !${EDITOR:-vi} shared.yaml
            kubectl apply -f shared.yaml
            kubectl get pod shared
            ```

            READY should show `2/2`, meaning both containers are running.
            """,
            check=check_shared,
            solution="""
sed -i 's/name: TODO .*/name: html/' shared.yaml
kubectl apply -f shared.yaml
kubectl wait --for=condition=Ready pod/shared --timeout=90s
""",
            hints=[
                "The volume is called `html` (under `spec.volumes`). Use that as `name:` in both `volumeMounts`.",
                "Pods are mostly immutable. If `apply` fails, `kubectl delete pod shared` first.",
            ],
        ),
        Quiz(
            title="Read through the other container",
            text="""
            `-c` picks a container in a multi-container Pod. Read the file through the
            **nginx** container, which never wrote it:

            ```
            kubectl exec shared -c web -- cat /usr/share/nginx/html/index.html
            ```

            What does the file contain?
            """,
            answers=token,
            hints=["It looks like `token-12345`."],
            explain="""
            On the node, an emptyDir is just a directory under
            `/var/lib/kubelet/pods/<pod-uid>/volumes/`, bind-mounted into both
            containers. Delete the Pod and the directory, with the token, is gone.
            """,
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
            Fill in `pvc.yaml` (access mode `ReadWriteOnce`, size `1Gi`) and apply it:

            ```
            !${EDITOR:-vi} pvc.yaml
            kubectl apply -f pvc.yaml
            kubectl get pvc
            ```
            """,
            check=check_pvc,
            solution="""
sed -i 's/- TODO .*/- ReadWriteOnce/; s/storage: TODO .*/storage: 1Gi/' pvc.yaml
kubectl apply -f pvc.yaml
""",
            hints=["`- ReadWriteOnce` under `accessModes`, and `storage: 1Gi`."],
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
            `db.yaml` is a Pod that mounts a PVC at `/data`. Set the claim name and
            apply it, then watch the PVC become `Bound` and a PV appear:

            ```
            !${EDITOR:-vi} db.yaml
            kubectl apply -f db.yaml
            kubectl get pvc,pv
            ```
            """,
            check=check_db,
            solution="""
sed -i 's/claimName: TODO .*/claimName: data/' db.yaml
kubectl apply -f db.yaml
kubectl wait --for=condition=Ready pod/db --timeout=90s
""",
            hints=["`claimName: data`"],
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
