# Built before a call and destroyed after it.

terraform {
  required_version = ">= 1.5.7"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.75" }
  }
}

variable "auth0_domain" {
  type        = string
  description = "For example dev-example.us.auth0.com, with no https://."
}

data "terraform_remote_state" "base" {
  backend = "local"
  config  = { path = "${path.module}/../base/terraform.tfstate" }
}

locals {
  base    = data.terraform_remote_state.base.outputs.shared
  account = split(":", local.base.google_provider_arn)[4]
  arn     = "arn:aws:bedrock-agentcore:${local.base.region}:${local.account}"
}

provider "aws" {
  region = local.base.region
  default_tags { tags = { Project = local.base.name } }
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["${local.arn}:gateway/${local.base.name}-*"]
    }
  }
}

# The gateway may fetch a user's own Google token, and nothing else.
data "aws_iam_policy_document" "gateway" {
  statement {
    actions = ["bedrock-agentcore:GetWorkloadAccessToken", "bedrock-agentcore:GetWorkloadAccessTokenForJWT"]
    resources = [
      "${local.arn}:workload-identity-directory/default",
      "${local.arn}:workload-identity-directory/default/workload-identity/${local.base.name}-*",
    ]
  }
  statement {
    actions = ["bedrock-agentcore:GetResourceOauth2Token"]
    resources = [
      "${local.arn}:workload-identity-directory/default",
      "${local.arn}:workload-identity-directory/default/workload-identity/${local.base.name}-*",
      "${local.arn}:token-vault/default",
      local.base.google_provider_arn,
    ]
  }
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.base.google_client_secret_arn]
  }
}

resource "aws_iam_role" "gateway" {
  name               = "${local.base.name}-gateway"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

resource "aws_iam_role_policy" "gateway" {
  name   = "gateway"
  role   = aws_iam_role.gateway.id
  policy = data.aws_iam_policy_document.gateway.json
}

resource "aws_bedrockagentcore_gateway" "this" {
  name          = local.base.name
  role_arn      = aws_iam_role.gateway.arn
  protocol_type = "MCP"

  # Every call must carry an unexpired Auth0 token issued for this gateway.
  authorizer_type = "CUSTOM_JWT"
  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url    = "https://${var.auth0_domain}/.well-known/openid-configuration"
      allowed_audience = [local.base.auth0_audience]
    }
  }

  # This version lets the gateway answer "the user must approve access first" with a link.
  protocol_configuration {
    mcp { supported_versions = ["2025-11-25"] }
  }

  depends_on = [aws_iam_role_policy.gateway]
}

resource "aws_bedrockagentcore_gateway_target" "calendar" {
  name               = "calendar"
  gateway_identifier = aws_bedrockagentcore_gateway.this.gateway_id
  description        = "Google Calendar, as the signed-in user"

  credential_provider_configuration {
    oauth {
      provider_arn       = local.base.google_provider_arn
      grant_type         = "AUTHORIZATION_CODE"
      default_return_url = "${local.base.app_url}/connect/callback"
      scopes             = ["https://www.googleapis.com/auth/calendar.events.owned"]
      custom_parameters  = { access_type = "offline" }
    }
  }

  target_configuration {
    mcp {
      open_api_schema {
        inline_payload { payload = file("${path.module}/../../openapi/calendar.json") }
      }
    }
  }
}

output "app_env" {
  description = "Settings for the chatbot. No secrets."
  value       = <<-EOT
    APP_URL=${local.base.app_url}
    AWS_REGION=${local.base.region}
    GATEWAY_URL=${aws_bedrockagentcore_gateway.this.gateway_url}
    AUTH0_DOMAIN=${var.auth0_domain}
    AUTH0_APP_CLIENT_ID=${local.base.auth0_client_id}
    AUTH0_AUDIENCE=${local.base.auth0_audience}
    AUTH0_CONNECTION=${local.base.auth0_connection}
  EOT
}
