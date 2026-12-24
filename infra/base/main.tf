# Stays up between demos. Holds what would otherwise need manual work on every rebuild:
# the Auth0 setup, and the Google connection, whose callback URL changes if it is recreated.

terraform {
  required_version = ">= 1.5.7"
  required_providers {
    aws   = { source = "hashicorp/aws", version = "~> 6.75" }
    auth0 = { source = "auth0/auth0", version = "~> 1.66" }
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { Project = var.name } }
}

# Reads AUTH0_DOMAIN, AUTH0_CLIENT_ID and AUTH0_CLIENT_SECRET from the environment.
provider "auth0" {}

variable "name" {
  type    = string
  default = "agent-control-demo"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "app_url" {
  type        = string
  default     = "http://localhost:8100"
  description = "Where the chatbot runs."
}

variable "google_client_id" {
  type = string
}

variable "google_client_secret_arn" {
  type        = string
  description = "Secrets Manager secret holding {\"client_secret\": \"...\"}. Created by hand so the value never enters Terraform state."
}

resource "auth0_resource_server" "gateway" {
  name           = "${var.name} gateway"
  identifier     = "https://${var.name}/gateway"
  signing_alg    = "RS256"
  token_lifetime = 600 # Ten minutes, so a stolen token is useful only briefly.

  allow_offline_access                            = false
  skip_consent_for_verifiable_first_party_clients = true
}

resource "auth0_client" "chatbot" {
  name                = "${var.name} chatbot"
  app_type            = "regular_web"
  oidc_conformant     = true
  is_first_party      = true
  grant_types         = ["authorization_code"]
  callbacks           = ["${var.app_url}/auth/callback"]
  allowed_logout_urls = [var.app_url]

  jwt_configuration { alg = "RS256" }
}

# A private user list with public sign-up turned off.
resource "auth0_connection" "users" {
  name     = "${var.name}-users"
  strategy = "auth0"
  options {
    disable_signup         = true
    brute_force_protection = true
  }
}

resource "auth0_connection_clients" "users" {
  connection_id   = auth0_connection.users.id
  enabled_clients = [auth0_client.chatbot.id]
}

resource "aws_bedrockagentcore_oauth2_credential_provider" "google" {
  name                       = "${var.name}-google"
  credential_provider_vendor = "GoogleOauth2"

  oauth2_provider_config {
    google_oauth2_provider_config {
      client_id            = var.google_client_id
      client_secret_source = "EXTERNAL"
      client_secret_config {
        secret_id = var.google_client_secret_arn
        json_key  = "client_secret"
      }
    }
  }
}

output "google_redirect_uri" {
  value       = aws_bedrockagentcore_oauth2_credential_provider.google.callback_url
  description = "Add this to the Google OAuth client as an authorized redirect URI."
}

output "shared" {
  description = "Values the demo stack reads."
  value = {
    name                     = var.name
    region                   = var.region
    app_url                  = var.app_url
    google_provider_arn      = aws_bedrockagentcore_oauth2_credential_provider.google.credential_provider_arn
    google_client_secret_arn = var.google_client_secret_arn
    auth0_client_id          = auth0_client.chatbot.client_id
    auth0_audience           = auth0_resource_server.gateway.identifier
    auth0_connection         = auth0_connection.users.name
  }
}
