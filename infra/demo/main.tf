# Built before a call and destroyed after it. Gives the gateway its tools: without this stack,
# neither the chatbot nor Claude can do anything.

terraform {
  required_version = ">= 1.5.7"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.75" }
  }

  backend "s3" { # The bucket name is given to "terraform init".
    key    = "demo.tfstate"
    region = "us-east-1"
  }
}

variable "state_bucket" {
  type        = string
  description = "Where the base stack's state is kept. Printed by infra/github."
}

data "terraform_remote_state" "base" {
  backend = "s3"
  config  = { bucket = var.state_bucket, key = "base.tfstate", region = "us-east-1" }
}

locals {
  base = data.terraform_remote_state.base.outputs.shared
}

provider "aws" {
  region = local.base.region
  default_tags { tags = { Project = local.base.name } }
}

resource "aws_bedrockagentcore_gateway_target" "calendar" {
  name               = "calendar"
  gateway_identifier = local.base.gateway_id
  description        = "Google Calendar, as the signed-in user"

  credential_provider_configuration {
    oauth {
      provider_arn       = local.base.google_provider_arn
      grant_type         = "AUTHORIZATION_CODE"
      default_return_url = "${coalesce(local.base.portal_url, local.base.app_url)}/connect/callback" # The chatbot overrides this.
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

# The only thing the agent may do. Anything not named here is refused.
resource "aws_bedrockagentcore_policy" "calendar" {
  name             = "allow_calendar"
  description      = "Signed-in people may list and create events"
  policy_engine_id = local.base.policy_engine_id
  validation_mode  = "IGNORE_ALL_FINDINGS" # AWS may warn that this allows every signed-in user. It should.

  definition {
    cedar {
      statement = <<-EOT
        permit(
          principal is AgentCore::OAuthUser,
          action in [
            AgentCore::Action::"calendar___list_events",
            AgentCore::Action::"calendar___create_event"
          ],
          resource == AgentCore::Gateway::"${local.base.gateway_arn}"
        );
      EOT
    }
  }

  depends_on = [aws_bedrockagentcore_gateway_target.calendar] # AWS checks that the tools exist.
}

output "app_env" {
  description = "Settings for the chatbot. No secrets."
  value       = <<-EOT
    APP_URL=${local.base.app_url}
    AWS_REGION=${local.base.region}
    GATEWAY_URL=${local.base.gateway_url}
    AUTH0_DOMAIN=${local.base.auth0_domain}
    AUTH0_APP_CLIENT_ID=${local.base.auth0_client_id}
    AUTH0_AUDIENCE=${local.base.auth0_audience}
    AUTH0_CONNECTION=${local.base.auth0_connection}
  EOT
}
