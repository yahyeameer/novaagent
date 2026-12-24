# Deploying NOVA

One image, `nova-runtime`, holds the dashboard and the worker that runs agents. It is the same
image everywhere, so what works on one server works on the next.

| Where | How |
|---|---|
| Any Linux server with Docker | `deploy/install.sh` (below) |
| Kubernetes (EKS, GKE, AKS, k3s) | the chart in `deploy/kubernetes/nova` (below) |
| A client's AWS account, one server | Terraform in `deploy/aws`; step by step in `FIRST_DEPLOYMENT.md` |

**One client per deployment.** A second client gets a second container, namespace or stack, with
its own volume and keys.

**The dashboard is private.** It listens only on the machine or pod it runs in, and treats
whoever reaches it there as an administrator. You open it through a tunnel. Never publish the port.

## Any Linux server

Needs Docker, git, 2 CPUs, 4 GB of memory and 20 GB of disk.

```bash
git clone https://github.com/yahyeameer/novaagent && cd novaagent

# Claude, with your own key (it asks for the key)
deploy/install.sh --tenant acme --name "Acme Ltd" \
    --provider anthropic --model claude-sonnet-5-5 --key ANTHROPIC_API_KEY

# or Amazon Bedrock, on an AWS server that has a role allowed to use it
deploy/install.sh --tenant acme --name "Acme Ltd" \
    --provider bedrock --model eu.anthropic.claude-sonnet-5-5 --region eu-west-2
```

It builds the image, starts NOVA with one starter agent, waits until it is healthy and prints
how to open the dashboard. It starts again by itself after a reboot.

- **Update:** `git pull && deploy/install.sh --tenant acme`. If the new version does not start,
  the old one is put back.
- **Another client on the same server:** a different `--tenant` and `--port`.
- **Your own model server:** `--provider myserver --model NAME --endpoint https://... --key MY_KEY`.
- **Change a key:** run it again with `--key`.
- **Back everything up:**
  `docker stop nova-acme; docker cp nova-acme:/var/lib/nova - | gzip > acme.tar.gz; docker start nova-acme`.
  The file holds the client's keys, so keep it private.

The model options are used once, to write the starter files. Later, change the model in the
dashboard or in `deployment.yaml` on the volume.

## Kubernetes

```bash
# 1. Build and push to a registry your cluster can read. The tag comes from the commit.
IMAGE_NAME=ghcr.io/you/nova-runtime deploy/docker/build.sh
TAG=$(IMAGE_NAME=ghcr.io/you/nova-runtime deploy/docker/build.sh --print-tag)
docker push "$TAG"

# 2. Keys, unless you use Bedrock with an AWS role
kubectl create namespace acme
kubectl -n acme create secret generic nova-keys --from-literal=ANTHROPIC_API_KEY=...

# 3. Install
helm install nova deploy/kubernetes/nova -n acme \
    --set image.repository=ghcr.io/you/nova-runtime,image.tag="${TAG##*:}" \
    --set tenant.id=acme,tenant.name="Acme Ltd" \
    --set model.provider=anthropic,model.name=claude-sonnet-5-5 \
    --set existingSecret=nova-keys

# 4. Open the dashboard
kubectl -n acme port-forward statefulset/nova 8787:8787     # http://localhost:8787
```

Update with `helm upgrade` and the new tag. `helm uninstall` keeps the volume, so nothing is lost
until you delete the volume claim yourself.

There is always exactly one pod. NOVA keeps its state in SQLite, so the volume must be block
storage (EBS, Persistent Disk, Longhorn, local disk), never NFS or EFS.

On EKS, give the pod's service account a role instead of a key: set
`serviceAccount.annotations."eks\.amazonaws\.com/role-arn"`, or use EKS Pod Identity.

## Amazon Bedrock

| Where NOVA runs | How it signs in |
|---|---|
| EC2 through `deploy/aws` | the server's own role, already limited to the models you list |
| EKS | the pod's role |
| Anywhere else | a Bedrock API key: `--key AWS_BEARER_TOKEN_BEDROCK` |

- Model access has to be open for the account first. Anthropic models ask for a short use-case
  form in the Bedrock console, once per account.
- Most current Claude models are offered only as cross-region profiles, whose ids start with
  `eu.`, `us.` or `global.`. `eu.` keeps requests inside the EU's Bedrock regions; `global.` does not.
- A role needs `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the profile
  **and** on the model behind it in every region the profile uses. `deploy/aws/iam.tf` shows both.

## When something is wrong

```bash
docker exec nova-acme nova doctor /var/lib/nova/bundle     # can each agent sign in?
docker exec nova-acme nova status                          # what is on the board?
docker logs --tail 50 nova-acme
```

| You see | It means |
|---|---|
| `Address already in use` | another program or client has that port; use `--port` |
| `not writable by uid 10001` | the volume belongs to another user: `chown -R 10001:10001` it |
| `AccessDenied` from Bedrock | the role lacks the profile or the model behind it, or model access is not open |
| `the worker stopped ... restarting` again and again | the lines above it say why; the dashboard stays up |

## What has been tested, and what has not

Run for real: building the image, the installer (new, update, undoing a bad update, two clients,
a hard kill), and the chart on a local Kubernetes 1.34 cluster (install, agent task, dashboard,
pod kill, upgrade, uninstall).

Tested against stand-ins: Bedrock (a local server speaking its protocol, with an AWS role from a
stand-in metadata service) and Terraform (a mock AWS, and the boot script inside Amazon Linux 2023).

Not tested: a real AWS account, a real Bedrock model, EKS, GKE or AKS, and ARM servers.
