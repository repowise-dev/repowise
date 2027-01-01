/** The scanner's built-in kinds in words. */
const KIND_LABEL = new Map<string, string>([
  ["aws_access_key", "AWS access key"],
  ["azure_devops_pat", "Azure DevOps token"],
  ["concat_sql", "SQL joined from strings"],
  ["eval_call", "eval call"],
  ["exec_call", "exec call"],
  ["fstring_sql", "SQL in an f-string"],
  ["git_url_credentials", "Credentials in a git URL"],
  ["github_token", "GitHub token"],
  ["gitlab_token", "GitLab token"],
  ["google_api_key", "Google API key"],
  ["hardcoded_password", "Password in code"],
  ["hardcoded_secret", "Secret in code"],
  ["new_function_call", "new Function call"],
  ["os_system", "os.system call"],
  ["pickle_loads", "pickle.loads call"],
  ["private_key_pem", "Private key"],
  ["public_env_secret", "Secret in a public variable"],
  ["reject_unauthorized_false", "TLS check turned off"],
  ["security_sensitive_symbol", "Security-sensitive name"],
  ["slack_token", "Slack token"],
  ["stripe_key", "Stripe key"],
  ["subprocess_shell_true", "subprocess with shell=True"],
  ["template_literal_sql", "SQL in a template string"],
  ["tls_verify_false", "TLS check turned off"],
  ["unsafe_deserialization", "Unsafe deserialization"],
  ["unsafe_inner_html", "Unsafe inner HTML"],
  ["weak_hash", "Weak hash"],
]);

/** A finding's kind in words. A kind from a custom pattern reads as it was named. */
export function securityKindLabel(kind: string): string {
  return KIND_LABEL.get(kind) ?? kind.replace(/_/g, " ");
}
