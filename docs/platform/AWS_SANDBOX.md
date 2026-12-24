# Running agent code in an AWS sandbox

Optional and off by default. Without it, agents run commands wherever the runtime runs them
today, on any server. With it, every agent in the bundle runs shell commands, code and file
tools in Amazon Bedrock AgentCore Code Interpreter: a small virtual machine that AWS starts
for one session and wipes afterwards.

The agents themselves can run anywhere. Only the sandbox is in AWS, so this works from an EC2
instance, a Kubernetes cluster or any other server that can reach AWS.

## Setup

1. Add the block to the tenant's `deployment.yaml`:

   ```yaml
   sandbox:
     provider: aws-agentcore
     region: eu-west-1        # default: infrastructure.region
   ```

2. Create the sandbox. With NOVA's Terraform module, run `nova deploy render <bundle>`, then
   `terraform apply` in `deploy/aws`, and copy the `code_sandbox_id` output.

   Without it, create a custom code interpreter in the AWS console. Name it `nova_<tenant>`,
   with every hyphen in the tenant id written as an underscore. Give it no execution role and
   the `SANDBOX` network mode.

3. Add the id and apply:

   ```yaml
     code_interpreter_id: nova_acme-a1b2c3d4e5
   ```

   `nova doctor` warns until the id is there, and agents refuse to run commands until then.

| Setting | Default | Meaning |
|---|---|---|
| `session_seconds` | 3600 | Longest life of one session, 300 to 28800. AWS ends it then, busy or not. |
| `internet` | `false` | Whether sandboxed code can go online. Off, it can reach Amazon S3 only. Applied by Terraform; set the network mode yourself if you use the console. |

The runtime needs the `bedrock` extra (`boto3`) and AWS credentials that allow
`StartCodeInterpreterSession`, `InvokeCodeInterpreter` and `StopCodeInterpreterSession` on this
interpreter's ARN and nothing else. On the EC2 deployment the instance role has them. On any
other server, put `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in each agent's `.env`.

## How tenants stay apart

- Each tenant has its own interpreter, and its id contains the tenant's name. NOVA refuses any
  other id when it loads the bundle, when it writes the agent, and again when the agent uses
  it. That includes `aws.codeinterpreter.v1`, which everything in an AWS account shares.
- The runtime role can use only its own tenant's interpreter. That holds even if NOVA is wrong.
- Every environment starts a new session. Sessions are never listed, resumed or shared.
- An agent whose profile has no AWS credentials of its own is refused when one process serves
  several agents. It never borrows the host's.
- The sandbox has no AWS identity, and this backend sends no environment variables into it.
- If AWS is down or refuses, the command fails. Nothing falls back to the host.

Approvals and tool policies apply exactly as before.

## Limits

- Files disappear with the session, after `session_seconds` or once it has been idle for the
  runtime's `terminal.lifetime_seconds` (300 by default). Agents are told to put results in
  their answer.
- Browser tools, MCP servers and other tools that are not commands still run where they ran.
- A tenant id can have at most 43 characters.
- AgentCore is not offered in every AWS region, and AWS bills for it by use.

## What has been tested

The tests run the installed plugin through the runtime's own shell against a stand-in for AWS,
and check every request against the published AWS service model. The Terraform was planned
against a mock provider with the sandbox on and off. **It has not run against a real AWS
sandbox yet.** Treat the first real one as a first.
