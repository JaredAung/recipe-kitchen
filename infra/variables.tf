variable "region" {
  description = "AWS region of the queue, cluster and service."
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Name of the poller function and its related resources."
  type        = string
  default     = "recipe-kitchen-worker-poller"
}

variable "queue_name" {
  description = "Existing SQS jobs queue. Terraform reads it but does not manage it."
  type        = string
  default     = "recipe-kitchen-jobs"
}

variable "cluster_name" {
  description = "Existing ECS cluster that runs the worker."
  type        = string
  default     = "cheerful-cat-gzkoma"
}

variable "service_name" {
  description = "Existing ECS worker service. The poller sets its desired count to 0 or 1."
  type        = string
  default     = "recipe-kitchen-worker"
}

variable "max_workers" {
  description = "Most worker tasks that may run at once. Also bounds parallel Gemini and ElevenLabs calls."
  type        = number
  default     = 3

  validation {
    condition     = var.max_workers >= 1 && var.max_workers <= 10
    error_message = "max_workers must be between 1 and 10."
  }
}

variable "jobs_per_worker" {
  description = "Backlog one worker is expected to absorb. Each worker runs one job at a time."
  type        = number
  default     = 1

  validation {
    condition     = var.jobs_per_worker >= 1
    error_message = "jobs_per_worker must be at least 1."
  }
}

variable "idle_minutes" {
  description = "How long the queue must stay empty before the worker is stopped."
  type        = number
  default     = 15

  validation {
    condition     = var.idle_minutes >= 1
    error_message = "idle_minutes must be at least 1."
  }
}

variable "schedule" {
  description = "How often the poller checks the queue."
  type        = string
  default     = "rate(1 minute)"
}
