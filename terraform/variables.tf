variable "aws_region"       { default = "us-east-1" }
variable "environment"      { default = "dev" }
variable "project_name"     { default = "llm-eval" }
variable "rag_endpoint_url" { default = "http://localhost:8080/query" }
variable "alert_email"      { default = "bjw2577@gmail.com" }
variable "score_threshold"  { default = "0.70" }
variable "eval_schedule"    { default = "rate(1 hour)" }
