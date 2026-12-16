# Poller: once a minute, scale the ECS worker service with the jobs queue depth
# (up to max_workers) and stop it after it has been idle. The queue, cluster and service already exist
# and are only read here.

data "aws_sqs_queue" "jobs" {
  name = var.queue_name
}

data "aws_ecs_cluster" "worker" {
  cluster_name = var.cluster_name
}

data "aws_ecs_service" "worker" {
  service_name = var.service_name
  cluster_arn  = data.aws_ecs_cluster.worker.arn
}

# Time of the last tick that saw work. The poller writes it; Terraform only creates it.
resource "aws_ssm_parameter" "last_busy" {
  name  = "/recipe-kitchen/worker/last-busy"
  type  = "String"
  value = "0"

  lifecycle {
    ignore_changes = [value]
  }
}

data "archive_file" "poller" {
  type        = "zip"
  source_file = "${path.module}/poller/handler.py"
  output_path = "${path.module}/.build/poller.zip"
}

resource "aws_cloudwatch_log_group" "poller" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = 14
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "poller" {
  name               = "${var.name}-role"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  role       = aws_iam_role.poller.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "poller" {
  statement {
    actions   = ["sqs:GetQueueAttributes"]
    resources = [data.aws_sqs_queue.jobs.arn]
  }

  statement {
    actions   = ["ecs:DescribeServices", "ecs:UpdateService"]
    resources = [data.aws_ecs_service.worker.arn]
  }

  statement {
    actions   = ["ssm:GetParameter", "ssm:PutParameter"]
    resources = [aws_ssm_parameter.last_busy.arn]
  }
}

resource "aws_iam_role_policy" "poller" {
  name   = "scale-worker"
  role   = aws_iam_role.poller.id
  policy = data.aws_iam_policy_document.poller.json
}

resource "aws_lambda_function" "poller" {
  function_name    = var.name
  role             = aws_iam_role.poller.arn
  runtime          = "python3.13"
  handler          = "handler.handler"
  filename         = data.archive_file.poller.output_path
  source_code_hash = data.archive_file.poller.output_base64sha256
  timeout          = 30
  memory_size      = 128

  environment {
    variables = {
      QUEUE_URL       = data.aws_sqs_queue.jobs.url
      CLUSTER         = var.cluster_name
      SERVICE         = var.service_name
      IDLE_SECONDS    = tostring(var.idle_minutes * 60)
      MAX_WORKERS     = tostring(var.max_workers)
      JOBS_PER_WORKER = tostring(var.jobs_per_worker)
      LAST_BUSY_PARAM = aws_ssm_parameter.last_busy.name
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.poller,
    aws_iam_role_policy_attachment.logs,
  ]
}

resource "aws_cloudwatch_event_rule" "tick" {
  name                = "${var.name}-schedule"
  schedule_expression = var.schedule
}

resource "aws_cloudwatch_event_target" "poller" {
  rule = aws_cloudwatch_event_rule.tick.name
  arn  = aws_lambda_function.poller.arn
}

resource "aws_lambda_permission" "events" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.poller.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.tick.arn
}
