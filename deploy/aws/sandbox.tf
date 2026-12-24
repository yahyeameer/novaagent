# ---------------------------------------------------------------------------
# The tenant's code sandbox. Created only when the bundle asks for one.
#
# The name carries the tenant id, and AWS builds the interpreter's id from the name. NOVA
# refuses an id that does not start with its own tenant, so the name is a control and must
# stay in step with nova/spec/sandbox.py.
#
# No execution role: code in the sandbox holds no AWS identity, so it can reach nothing in
# this account.
#
# Through CloudFormation because the AWS provider this module pins has no resource for it,
# and a major provider upgrade is a separate change.
# ---------------------------------------------------------------------------

resource "aws_cloudformation_stack" "code_sandbox" {
  count = var.code_sandbox_enabled ? 1 : 0

  name = "${local.name_prefix}-code-sandbox"

  template_body = jsonencode({
    AWSTemplateFormatVersion = "2010-09-09"
    Description              = "NOVA code sandbox for tenant ${var.tenant_id}"
    Resources = {
      Sandbox = {
        Type = "AWS::BedrockAgentCore::CodeInterpreterCustom"
        Properties = {
          Name                 = "nova_${replace(var.tenant_id, "-", "_")}"
          Description          = "NOVA code sandbox for tenant ${var.tenant_id}"
          NetworkConfiguration = { NetworkMode = var.code_sandbox_internet ? "PUBLIC" : "SANDBOX" }
        }
      }
    }
    Outputs = {
      Id  = { Value = { "Fn::GetAtt" = ["Sandbox", "CodeInterpreterId"] } }
      Arn = { Value = { "Fn::GetAtt" = ["Sandbox", "CodeInterpreterArn"] } }
    }
  })
}

locals {
  # This tenant's interpreter and no other. Empty when there is no sandbox.
  code_sandbox_arns = [for stack in aws_cloudformation_stack.code_sandbox : stack.outputs["Arn"]]

  # Use, not manage: nothing here can create, change or list a sandbox.
  code_sandbox_actions = [
    "bedrock-agentcore:InvokeCodeInterpreter",
    "bedrock-agentcore:StartCodeInterpreterSession",
    "bedrock-agentcore:StopCodeInterpreterSession",
  ]
}
