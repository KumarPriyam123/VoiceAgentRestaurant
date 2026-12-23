variable "name" {
  description = "Prefix of every resource's name."
  type        = string
  default     = "orderbol"
}

variable "region" {
  type    = string
  default = "ap-south-1"
}

variable "api_domain" {
  description = "Host name of the API, such as api.example.com. Its zone is made here; its owner points the name servers at it."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9-]+\\.)+[a-z]{2,}$", var.api_domain))
    error_message = "Write a host name in lower case, without https:// or a slash."
  }
}

variable "web_origin" {
  description = "Where the web app is served, such as https://orderbol.vercel.app. Only this page may open a call."
  type        = string

  validation {
    condition     = can(regex("^https://[a-z0-9.-]+$", var.web_origin))
    error_message = "Write an https:// origin without a path or a closing slash."
  }
}

variable "alert_email" {
  description = "Gets the budget and health alarms. The address must confirm the subscription once."
  type        = string
}

variable "github_repository" {
  description = "Subject prefix of the repository in GitHub's OIDC tokens: owner@owner-id/name@repository-id."
  type        = string
  default     = "KumarPriyam123@207655150/VoiceAgentRestaurant@1488291924"
}

variable "monthly_budget_usd" {
  description = "Alarm limit for the whole account. Lower it for a moment to see the alarm fire."
  type        = number
  default     = 25
}

variable "retention_days" {
  description = "RETENTION_DAYS of every service, and the age at which the bucket deletes a recording (I7)."
  type        = number
  default     = 30
}

variable "settings" {
  description = "Plain settings per service that are the owner's choice, such as { voice = { VOICE_STT = \"sarvam\" } }. Never a secret."
  type        = map(map(string))
  default     = {}
}

variable "paused" {
  description = "Between demos: no service and no load balancer exists. scripts/aws-up.sh and aws-down.sh set it."
  type        = bool
  default     = true
}
