import subprocess

from k8stutor.kube import CLUSTER, KubeError, dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, require_deployment_ready, require_pod_ready

WORKER = f"{CLUSTER}-worker"
MASTER = f"{CLUSTER}-control-plane"
MANIFESTS = "/etc/kubernetes/manifests"

# Keep a copy of every file that the lesson breaks, so that the cleanup can always put it back.
SETUP = f"""
docker exec @cluster@-control-plane sh -c 'mkdir -p /root/k8stutor && cp -n {MANIFESTS}/*.yaml /root/k8stutor/'
docker exec @cluster@-worker sh -c 'mkdir -p /root/k8stutor && cp -n /var/lib/kubelet/config.yaml /root/k8stutor/'
kubectl create deployment web --image=nginx:1.27-alpine --replicas=4 --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl rollout status deployment/web --timeout=120s >/dev/null
"""

CLEANUP = f"""
docker exec @cluster@-worker sh -c '
  [ -e /root/k8stutor/config.yaml ] || exit 0
  cmp -s /root/k8stutor/config.yaml /var/lib/kubelet/config.yaml || {{ cat /root/k8stutor/config.yaml > /var/lib/kubelet/config.yaml; systemctl restart kubelet; }}
  systemctl start kubelet; rm -r /root/k8stutor'
docker exec @cluster@-control-plane sh -c '
  [ -d /root/k8stutor ] || exit 0
  for f in /root/k8stutor/*.yaml; do cmp -s "$f" {MANIFESTS}/"$(basename "$f")" || cat "$f" > {MANIFESTS}/"$(basename "$f")"; done
  rm -rf /root/k8stutor /var/lib/etcd/backup.db'
for i in $(seq 60); do kubectl get --raw /readyz >/dev/null 2>&1 && break; sleep 3; done
kubectl wait --for=condition=Ready node --all --timeout=180s
kubectl wait --for=condition=Ready pod -n kube-system -l tier=control-plane --timeout=180s
kubectl delete namespace nodes --ignore-not-found --wait=true
"""


def breaks(what: str) -> str:
    """Bash that checks that the previous fault is repaired before making the next one."""
    return """
kubectl wait --for=condition=Ready node --all --timeout=5s >/dev/null 2>&1 \\
  || { echo "A node isn't Ready yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }
kubectl wait --for=condition=Ready pod -n kube-system -l tier=control-plane --timeout=5s >/dev/null 2>&1 \\
  || { echo "The control plane isn't healthy yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }
""" + what


STOP_KUBELET = breaks("""
docker exec @cluster@-worker systemctl stop kubelet
kubectl wait --for=condition=Ready=Unknown node/@cluster@-worker --timeout=150s >/dev/null
""")

BAD_CONFIG = breaks("""
docker exec @cluster@-worker sh -c 'echo "maxPods: lots" >> /var/lib/kubelet/config.yaml; systemctl restart kubelet || true'
kubectl wait --for=condition=Ready=Unknown node/@cluster@-worker --timeout=150s >/dev/null
""")

BAD_SCHEDULER = breaks(f"""
docker exec @cluster@-control-plane sh -c '
  sed "s/--leader-elect=true/--leader-elect=yes/" {MANIFESTS}/kube-scheduler.yaml > /tmp/s.yaml && cat /tmp/s.yaml > {MANIFESTS}/kube-scheduler.yaml; rm /tmp/s.yaml'
sleep 15
kubectl run waiting --image=busybox:1.37 -- sleep infinity >/dev/null
""")

BAD_API = breaks(f"""
docker exec @cluster@-control-plane sh -c '
  sed "s/--etcd-servers=https:\\/\\/127.0.0.1:2379/--etcd-servers=https:\\/\\/127.0.0.1:2378/" {MANIFESTS}/kube-apiserver.yaml > /tmp/a.yaml && cat /tmp/a.yaml > {MANIFESTS}/kube-apiserver.yaml; rm /tmp/a.yaml'
for i in $(seq 40); do kubectl get --raw /readyz >/dev/null 2>&1 || break; sleep 2; done
sleep 20
""")


def on_node(node: str, *cmd: str) -> tuple[int, str]:
    r = subprocess.run(["docker", "exec", node, *cmd], capture_output=True, text=True, timeout=30)
    return r.returncode, (r.stdout + r.stderr).strip()


def node_ready(k, name: str) -> bool:
    n = k.get("node", name, ns=None)
    return bool(n) and any(c["type"] == "Ready" and c["status"] == "True" for c in dig(n, "status.conditions", []))


def check_worker(k):
    rc, state = on_node(WORKER, "systemctl", "is-active", "kubelet")
    if rc != 0:
        fail(f"The kubelet on `{WORKER}` is `{state}`. `journalctl -u kubelet` on the node says why.")
    if not node_ready(k, WORKER):
        fail(f"The kubelet runs, but node `{WORKER}` isn't Ready yet. Give it a few seconds.")
    return f"`{WORKER}` is back."


def check_config(k):
    _, conf = on_node(WORKER, "cat", "/var/lib/kubelet/config.yaml")
    if "maxPods: lots" in conf:
        fail("`/var/lib/kubelet/config.yaml` on the node still says `maxPods: lots`.")
    return check_worker(k)


def check_scheduler(k):
    _, conf = on_node(MASTER, "cat", f"{MANIFESTS}/kube-scheduler.yaml")
    if "--leader-elect=yes" in conf:
        fail("The scheduler's manifest still has the bad option.")
    p = k.get("pod", f"kube-scheduler-{MASTER}", ns="kube-system")
    if not p or not any(c["type"] == "Ready" and c["status"] == "True" for c in dig(p, "status.conditions", [])):
        fail("The scheduler isn't running yet. The kubelet notices the changed file within half a minute.")
    require_pod_ready(k, "waiting")
    return "The scheduler is back, and `waiting` got a node at once."


def check_api(k):
    try:
        if k.kubectl("get", "--raw", "/readyz", timeout=15).stdout.strip() != "ok":
            fail("The API server doesn't answer yet. After you have corrected the file, it can take a minute.")
        require_deployment_ready(k, "web", replicas=4)
    except KubeError:
        fail("The API server doesn't answer yet. After you have corrected the file, it can take a minute.")
    return "The API server answers, and `web` never noticed."


def check_snapshot(k):
    rc, _ = on_node(MASTER, "test", "-s", "/var/lib/etcd/backup.db")
    if rc != 0:
        fail(f"There is no file `/var/lib/etcd/backup.db` on `{MASTER}` yet.")
    r = k.kubectl("exec", "-n", "kube-system", f"etcd-{MASTER}", "--", "etcdutl", "snapshot", "status", "/var/lib/etcd/backup.db")
    if r.returncode != 0:
        fail(f"The file is not a complete snapshot: {r.stderr.strip()[-200:]}")
    return "You have a copy of everything that the cluster knows."


LESSON = Lesson(
    title="Broken nodes and control plane",
    summary="repair the cluster itself",
    namespace="nodes",
    setup=SETUP,
    cleanup=CLEANUP,
    steps=[
        Page(
            title="Below the API",
            text="""
            Until now, the cluster itself always worked, and kubectl could tell you what was
            wrong. In this lesson the tutor breaks the machinery. If you run clusters yourself,
            this is the part where your Linux knowledge counts.

            On every node there are two ordinary services, containerd and the kubelet. On the
            control plane, the rest runs as **static Pods**: the kubelet reads their manifests
            from a directory on the disk, so they can start without an API server.

            ```diagram
             control-plane node                      worker node
             ┌───────────────────────────────┐       ┌─────────────────────────┐
             │ systemd: containerd, kubelet  │       │ systemd: containerd,    │
             │   │ /etc/kubernetes/manifests │       │          kubelet        │
             │   ├─▶ etcd                    │       │   │ told by the         │
             │   ├─▶ kube-apiserver ◀────────┼───────┼───┘ API server          │
             │   ├─▶ kube-scheduler          │       │   └─▶ your Pods         │
             │   └─▶ controller-manager      │       │                         │
             └───────────────────────────────┘       └─────────────────────────┘
            ```

            Your nodes are containers with systemd in them. Where you would use `ssh` with a
            real machine, you use `docker exec` here:

            ```
            docker exec -it @cluster@-worker bash
            ```

            Do that in a shell of your own (press `s`). Everything that the tutor breaks is put
            right when you leave or reset the lesson, so there is nothing to be afraid of.
            """,
        ),
        Quiz(
            title="Look around",
            text=f"""
            Look at both kinds of node while they still work:

            ```
            !docker exec @cluster@-worker systemctl status kubelet --no-pager
            !docker exec @cluster@-worker crictl ps
            !docker exec @cluster@-control-plane ls {MANIFESTS}
            ```

            `crictl` is `docker ps` for Kubernetes nodes. It asks containerd directly, so it
            also works when the API server is down.

            How many static Pods does the control plane have?
            """,
            answers=["4", "four"],
            hints=["One for each file in the directory."],
            explain="""
            Four: etcd, kube-apiserver, kube-controller-manager and kube-scheduler. To change
            one of them, you edit its file, and the kubelet restarts it. To stop it, you move the
            file somewhere else.
            """,
        ),
        Quiz(
            title="A node is lost",
            setup=STOP_KUBELET,
            text="""
            A node has a problem:

            ```
            kubectl get nodes
            kubectl describe node @cluster@-worker
            ```

            The conditions say `Kubelet stopped posting node status`. The API server only knows
            that it hasn't heard from it, so now you have to look on the node itself.

            Is it the machine, the network, containerd or the kubelet? Answer with the name of
            the service that isn't running.
            """,
            answers=["kubelet", "the kubelet", "kubelet.service"],
            hints=[
                "`docker exec @cluster@-worker systemctl status containerd kubelet --no-pager`",
            ],
            explain="""
            The kubelet. It should report every ten seconds. After about 40 seconds of silence,
            the control plane calls the node `NotReady`.
            """,
        ),
        Quiz(
            title="And its Pods?",
            text="""
            The node is `NotReady`, and the kubelet doesn't run. What about the containers that
            it had started? Look on the node:

            ```
            !docker exec @cluster@-worker crictl ps
            ```

            Are they still running? (yes or no)
            """,
            answers=["yes", "y"],
            explain="""
            Yes. The kubelet starts and watches containers, but containerd runs them, so they
            don't stop with it. Still, their Pods are taken out of the Services, because nobody
            vouches for them. After five minutes, replacements are created on other nodes. So a
            node that is `NotReady` for a minute does less harm than a hasty reboot.
            """,
        ),
        Task(
            title="Bring it back",
            text="""
            Get the node Ready again.
            """,
            check=check_worker,
            solution="docker exec @cluster@-worker systemctl start kubelet",
            hints=["As with any service: `systemctl start`, on the node."],
        ),
        Quiz(
            title="Lost again",
            setup=BAD_CONFIG,
            text="""
            The same node, the same symptom. But this time, starting the service doesn't help:
            it dies again and again. Read what it says:

            ```
            !docker exec @cluster@-worker journalctl -u kubelet --no-pager -n 20
            ```

            Its settings are in `/var/lib/kubelet/config.yaml`. Which field there has a value
            that the kubelet can't read?
            """,
            answers=["maxPods"],
            hints=["Look for a line with `failed to load kubelet config file`. It ends with the name of the field."],
            explain="""
            `maxPods` has to be a number, and it says `lots`. A mistyped setting that is only
            noticed at the next restart is a classic, just as with sshd. For an ordinary service
            you would check the file first; the kubelet has no such option.
            """,
        ),
        Task(
            title="Correct the setting",
            text="""
            Remove the bad line, and get the node Ready.

            There is no editor on the node. Use `sed`, or copy the file out and back:

            ```
            docker cp @cluster@-worker:/var/lib/kubelet/config.yaml .
            docker cp config.yaml @cluster@-worker:/var/lib/kubelet/config.yaml
            ```
            """,
            check=check_config,
            solution="docker exec @cluster@-worker sh -c \"sed -i '/^maxPods: lots/d' /var/lib/kubelet/config.yaml && systemctl restart kubelet\"",
            hints=["`docker exec @cluster@-worker sed -i '/^maxPods/d' /var/lib/kubelet/config.yaml`, and then restart the kubelet if it doesn't come up by itself."],
        ),
        Quiz(
            title="A Pod that nobody places",
            setup=BAD_SCHEDULER,
            text="""
            All nodes are Ready. But a new Pod, `waiting`, stays Pending:

            ```
            kubectl get pods
            kubectl describe pod waiting
            ```

            In lesson @n:scheduling@, a Pending Pod always had an event that said why. This one
            has no events at all. Which component should have written one, but isn't running?
            """,
            answers=["kube-scheduler", "scheduler", "the scheduler", "the kube-scheduler"],
            hints=[
                "Who decides where a Pod goes?",
                "`kubectl get pods -n kube-system`",
            ],
            explain="""
            The scheduler. Everything that already runs keeps running, and that makes it easy to
            miss: only new Pods wait. "Pending without an event" is the sign to remember.
            """,
        ),
        Task(
            title="Repair the scheduler",
            text=f"""
            Find out why it doesn't start, and correct it. The API server still works, so its
            log is where you are used to finding it:

            ```
            kubectl logs -n kube-system kube-scheduler-@cluster@-control-plane
            ```

            It is a static Pod. `kubectl edit` doesn't work on those: what you see in the API is
            only a copy. The original is in `{MANIFESTS}` on the node.
            """,
            check=check_scheduler,
            solution=f"docker exec @cluster@-control-plane sed -i 's/--leader-elect=yes/--leader-elect=true/' {MANIFESTS}/kube-scheduler.yaml",
            hints=[
                "The log says which option has an invalid argument. It wants `true` or `false`.",
                f"`docker exec @cluster@-control-plane sed -i 's/--leader-elect=yes/--leader-elect=true/' {MANIFESTS}/kube-scheduler.yaml`",
            ],
            timeout=180,
        ),
        Quiz(
            title="Silence",
            setup=BAD_API,
            text="""
            And now the worst one. Try anything with kubectl:

            ```
            kubectl get nodes
            ```

            The API server is down. (The tutor may suggest that you create a new cluster. Don't:
            this one can be saved.) Without the API you have to ask the node:

            ```
            !docker exec @cluster@-control-plane crictl ps -a --name kube-apiserver
            !docker exec @cluster@-control-plane sh -c 'crictl logs --tail 20 $(crictl ps -a -q --name kube-apiserver | head -1)'
            ```

            It can't reach its database. On which **port** does it try?
            """,
            answers=["2378"],
            hints=[
                "Look for `127.0.0.1:` in the log, together with `connection refused`.",
                "If the log is empty, the container has just been restarted. Try again after a few seconds.",
            ],
            explain="""
            Port 2378, but etcd listens on 2379. `crictl ps` shows that etcd itself is running.
            So the API server is given the wrong address.
            """,
        ),
        Task(
            title="Bring the API back",
            text=f"""
            Correct the address in the API server's manifest, in `{MANIFESTS}` on the control
            plane. The kubelet starts it again by itself, but it can take a minute.

            Then check whether `web` has suffered.
            """,
            check=check_api,
            solution=f"docker exec @cluster@-control-plane sed -i 's/127.0.0.1:2378/127.0.0.1:2379/' {MANIFESTS}/kube-apiserver.yaml",
            hints=[
                f"`docker exec @cluster@-control-plane grep etcd-servers {MANIFESTS}/kube-apiserver.yaml`",
                "The same trick with `sed` as before.",
                "If nothing happens after two minutes, `docker exec @cluster@-control-plane systemctl restart kubelet` makes it try at once.",
            ],
            timeout=300,
        ),
        Page(
            title="What you can lose",
            text="""
            Let's take stock. While the API server was down, `web` kept running, and it would
            have kept answering customers. What stops when a part of the control plane stops:

            | Down | What no longer works | What goes on |
            |---|---|---|
            | scheduler | new Pods get no node | everything that runs |
            | controller-manager | nothing is replaced or scaled | everything that runs |
            | API server | kubectl, and every change | everything that runs |
            | etcd | the same as the API server | everything that runs |
            | kubelet | its node | its containers, but outside the Services |

            So a broken control plane is urgent, but you have time to think. The exception is
            **etcd's data**. If that is gone, the containers still run, but nobody knows any
            more what they were for. That is the one thing you must have a copy of.
            """,
        ),
        Task(
            title="Back up etcd",
            text="""
            Take a snapshot of etcd, in `/var/lib/etcd/backup.db` on the control plane. The
            program `etcdctl` is in the etcd container. It wants to know where etcd is, and
            needs certificates:

            ```
            kubectl exec -n kube-system etcd-@cluster@-control-plane -- etcdctl --endpoints=https://127.0.0.1:2379 --cacert=/etc/kubernetes/pki/etcd/ca.crt --cert=/etc/kubernetes/pki/etcd/server.crt --key=/etc/kubernetes/pki/etcd/server.key snapshot save /var/lib/etcd/backup.db
            ```

            Check that it is complete:

            ```
            kubectl exec -n kube-system etcd-@cluster@-control-plane -- etcdutl snapshot status /var/lib/etcd/backup.db -w table
            ```
            """,
            check=check_snapshot,
            solution="kubectl exec -n kube-system etcd-@cluster@-control-plane -- etcdctl --endpoints=https://127.0.0.1:2379 --cacert=/etc/kubernetes/pki/etcd/ca.crt --cert=/etc/kubernetes/pki/etcd/server.crt --key=/etc/kubernetes/pki/etcd/server.key snapshot save /var/lib/etcd/backup.db",
            hints=["Copy the first command as it is."],
        ),
        Page(
            title="Restoring it",
            text=f"""
            You don't restore here, but you should know how it goes, before you need it:

            1. Stop the API server and etcd: move their manifests out of `{MANIFESTS}`.
            2. `etcdutl snapshot restore backup.db --data-dir /var/lib/etcd-new` makes a new
               data directory from the snapshot.
            3. Put it in the place of `/var/lib/etcd`.
            4. Move the manifests back.

            The cluster then believes that it is the moment of the snapshot. What has been
            created since is forgotten, and controllers start to delete and create until reality
            fits the old records.

            Three remarks for real life:

            - The snapshot contains **all Secrets**. Keep it as safe as the cluster itself, and
              not on the control plane's own disk.
            - It doesn't contain your data. The databases' disks need their own backup (lesson
              @n:shop_db@).
            - If everything is in git (lesson @n:gitops@), a new cluster is often faster than a
              restored one. A managed cluster (EKS, GKE, AKS) takes care of etcd for you. k3s
              does it differently: by default it uses SQLite, in a single file.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            Each fault had one place to look, one level lower than the last:

            ```diagram
             kubectl works:   get nodes, describe node, logs -n kube-system
                  │ if not
                  ▼
             on the node:     systemctl status kubelet containerd
                              journalctl -u kubelet
                              crictl ps -a, crictl logs
                  │ and then
                  ▼
             the files:       /etc/kubernetes/manifests, /var/lib/kubelet/config.yaml
            ```

            Two other common causes that you haven't seen here: a full disk (`describe node`
            shows `DiskPressure`), and expired certificates. With kubeadm they last one year,
            and `kubeadm certs check-expiration` shows when they run out. Put that one in your
            calendar.
            """,
        ),
        Quiz(
            title="Recall: no events",
            text="""
            New Pods stay Pending, without a single event. Which component do you check?
            """,
            answers=["scheduler", "kube-scheduler", "the scheduler", "the kube-scheduler"],
            explain="""
            The scheduler. If it were running and found no node, it would say so in an event.
            """,
        ),
        Quiz(
            title="Recall: without the API",
            text="""
            The API server is down, and you are logged in on the control plane. Which program
            lists the containers there?
            """,
            answers=["crictl", "crictl ps", "crictl ps -a"],
            explain="""
            `crictl ps -a`. It talks to containerd directly. `crictl logs <id>` shows the log.
            """,
        ),
    ],
)
