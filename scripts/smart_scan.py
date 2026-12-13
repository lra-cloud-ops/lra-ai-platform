#!/usr/bin/env python3
"""
LRA CloudOps — Smart Scan
Ejecuta un scan real (Trivy + Checkov, via cli/lra.py) sobre un repo de GitHub
y genera un informe ejecutivo con IA.

Regla de seguridad: si el scan real falla por cualquier motivo, este script
NUNCA inventa resultados. Aborta sin generar ni enviar ningún informe.
"""

import os
import sys
import json
import subprocess
import argparse
import re
from datetime import datetime, timezone

import anthropic
import resend
from security_utils import escape_html

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

PLATFORM_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LRA_CLI = os.path.join(PLATFORM_DIR, "cli", "lra.py")


def run_lra_scan(repo_url: str, org: str = "lra-cloud-ops") -> dict:
    """Ejecuta 'lra scan --github ... --output json' y devuelve el resultado real.

    No hay fallback con datos de ejemplo: si el scan falla, se lanza RuntimeError
    y el caller debe abortar sin enviar nada al cliente.
    """
    print(f"Scanning {repo_url}...")

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    try:
        result = subprocess.run(
            [sys.executable, LRA_CLI, "scan", "--github", repo_url, "--org", org, "--output", "json"],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=PLATFORM_DIR,
            env=env,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"Scan timed out after 300s for {repo_url}") from e

    stdout_lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
    if not stdout_lines:
        raise RuntimeError(
            f"lra scan produced no JSON output (exit code {result.returncode}). "
            f"stderr tail: {(result.stderr or '')[-2000:]}"
        )

    try:
        payload = json.loads(stdout_lines[-1])
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Could not parse scan output as JSON: {stdout_lines[-1][:500]}") from e

    if payload.get("status") == "error":
        raise RuntimeError(f"Scan failed: {payload.get('error')}")

    if result.returncode != 0:
        raise RuntimeError(f"lra scan exited with code {result.returncode}: {payload}")

    return payload


def detect_language(client_name: str, client_email: str) -> str:
    """
    Detecta idioma del cliente.
    Retorna 'es' si parece hispanohablante, 'en' para todo lo demás.
    """
    spanish_domains = ['.es', '.mx', '.ar', '.co', '.pe', '.cl',
                       '.ve', '.ec', '.bo', '.py', '.uy', '.cr',
                       '.pa', '.do', '.cu', '.gt', '.hn', '.sv', '.ni']

    email_lower = client_email.lower()

    # Detecta por dominio del email
    for domain in spanish_domains:
        if email_lower.endswith(domain):
            return 'es'

    return 'en'


def generate_executive_report(scan_results: dict, client_name: str, client_email: str) -> str:
    """Usa IA para generar un informe ejecutivo en lenguaje natural a partir de datos reales."""

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    lang = detect_language(client_name, client_email)

    lang_instruction = (
        "Escribe el informe COMPLETAMENTE EN ESPAÑOL. "
        "Firma como: 'Equipo de Seguridad — LRA CloudOps'"
        if lang == 'es'
        else
        "Write the report COMPLETELY IN ENGLISH. "
        "Sign off as: 'LRA CloudOps Security Team'"
    )

    prompt = f"""You are a senior DevOps security expert at LRA CloudOps.

A client has requested a free infrastructure security audit.
Here are the real technical scan results (Trivy vulnerability scan + Checkov IaC misconfiguration scan):

{json.dumps(scan_results, indent=2)}

{lang_instruction}

The report should:
1. Start with a clear PASS/FAIL verdict, taken directly from the "verdict" field above — never invent or soften it
2. Explain findings in non-technical language (for CTOs and managers)
3. List the top 3 most important findings, grounded only in the data provided
4. Give concrete, actionable recommendations
5. End with next steps (mention LRA CloudOps consulting services)

Keep it concise — max 400 words.
Be professional but approachable.
Do NOT mention technical tool names like Trivy or Checkov — translate findings to business impact.
Do NOT state or imply anything not supported by the scan data above.

Website: lracloudops.com
"""

    message = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=1000,
        messages=[{"role": "user", "content": prompt}],
    )

    return message.content[0].text


def send_report_email(
    client_name: str,
    client_email: str,
    repo_url: str,
    executive_report: str,
    scan_results: dict,
) -> bool:
    """Envía el informe por email usando Resend."""

    resend.api_key = os.environ["RESEND_API_KEY"]

    verdict = str(scan_results.get("verdict", "UNKNOWN"))
    verdict_html = escape_html(verdict)
    repo_url_html = escape_html(repo_url)
    executive_report_html = escape_html(executive_report)
    repo_name = re.sub(r"[\r\n]", " ", repo_url.rsplit("/", 1)[-1])[:100]
    verdict_emoji = "✅" if verdict == "PASS" else "❌"
    verdict_color = "#137333" if verdict == "PASS" else "#C5221F"

    lang = detect_language(client_name, client_email)

    if lang == 'es':
        subject = f"{verdict_emoji} Tu Auditoría de Seguridad — {repo_url.split('/')[-1]}"
        greeting = f"Hola {escape_html(client_name)},"
        intro = "Aquí está tu auditoría gratuita de seguridad para:"
        cta_text = "Ver nuestros servicios →"
        schedule_text = "📅 Agenda una llamada gratuita →"
    else:
        subject = f"{verdict_emoji} Your Infrastructure Security Audit — {repo_url.split('/')[-1]}"
        greeting = f"Hello {escape_html(client_name)},"
        intro = "Here is your free infrastructure security audit for:"
        cta_text = "View Our Services →"
        schedule_text = "📅 Schedule a free call →"

    # Only nudge toward a call when the audit found real issues to fix.
    if verdict != "PASS":
        schedule_btn = f"""
        <a href="https://lracloudops.com/contact" style="display:inline-block;background:#1A73E8;color:#FFFFFF;padding:12px 28px;border-radius:4px;text-decoration:none;font-weight:600;font-size:15px;margin-top:12px;">
          {schedule_text}
        </a>"""
    else:
        schedule_btn = ""

    trivy = scan_results.get("trivy", {})
    checkov = scan_results.get("checkov", {})

    html_content = f"""
<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="margin:0;padding:0;background:#F8F9FA;font-family:'Segoe UI',Arial,sans-serif;">
  <div style="max-width:600px;margin:0 auto;background:#FFFFFF;border-radius:8px;overflow:hidden;margin-top:24px;margin-bottom:24px;box-shadow:0 2px 8px rgba(0,0,0,0.08);">

    <!-- Header -->
    <div style="background:#1A73E8;padding:32px 40px;">
      <div style="color:#FFFFFF;font-size:22px;font-weight:700;letter-spacing:-0.02em;">LRA CloudOps</div>
      <div style="color:rgba(255,255,255,0.8);font-size:14px;margin-top:4px;">Security Audit Report</div>
    </div>

    <!-- Verdict banner -->
    <div style="background:{verdict_color};padding:16px 40px;">
      <span style="color:#FFFFFF;font-size:18px;font-weight:700;">{verdict_emoji} Audit Result: {verdict_html}</span>
    </div>

    <!-- Body -->
    <div style="padding:40px;">
      <p style="color:#5F6368;font-size:15px;margin:0 0 8px;">{greeting}</p>
      <p style="color:#5F6368;font-size:15px;margin:0 0 24px;">{intro}</p>

      <div style="background:#F8F9FA;border:1px solid #DADCE0;border-radius:6px;padding:12px 16px;margin-bottom:24px;">
        <code style="color:#1A73E8;font-size:14px;">{repo_url_html}</code>
      </div>

      <!-- Quick stats -->
      <table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin-bottom:32px;">
        <tr>
          <td style="background:#F8F9FA;border:1px solid #DADCE0;border-radius:6px;padding:16px;text-align:center;width:33%;">
            <div style="font-size:28px;font-weight:900;color:#C5221F;">{trivy.get('critical', 0)}</div>
            <div style="font-size:12px;color:#5F6368;margin-top:4px;">Critical</div>
          </td>
          <td style="background:#F8F9FA;border:1px solid #DADCE0;border-radius:6px;padding:16px;text-align:center;width:33%;">
            <div style="font-size:28px;font-weight:900;color:#F29900;">{trivy.get('high', 0)}</div>
            <div style="font-size:12px;color:#5F6368;margin-top:4px;">High</div>
          </td>
          <td style="background:#F8F9FA;border:1px solid #DADCE0;border-radius:6px;padding:16px;text-align:center;width:33%;">
            <div style="font-size:28px;font-weight:900;color:#137333;">{checkov.get('terraform', {}).get('passed', 0) + checkov.get('dockerfile', {}).get('passed', 0) + checkov.get('kubernetes', {}).get('passed', 0)}</div>
            <div style="font-size:12px;color:#5F6368;margin-top:4px;">Checks Passed</div>
          </td>
        </tr>
      </table>

      <!-- Executive report -->
      <div style="background:#F8F9FA;border-left:4px solid #1A73E8;border-radius:0 6px 6px 0;padding:24px;margin-bottom:32px;">
        <div style="color:#202124;font-size:15px;line-height:1.7;white-space:pre-wrap;">{executive_report_html}</div>
      </div>

      <!-- CTA -->
      <div style="text-align:center;margin-bottom:32px;">
        <a href="https://lracloudops.com/services" style="display:inline-block;background:#1A73E8;color:#FFFFFF;padding:14px 32px;border-radius:4px;text-decoration:none;font-weight:600;font-size:15px;">
          {cta_text}
        </a>
        {schedule_btn}
      </div>

      <hr style="border:none;border-top:1px solid #DADCE0;margin:32px 0;">

      <p style="color:#9AA0A6;font-size:13px;text-align:center;margin:0;">
        LRA CloudOps · Las Palmas de Gran Canaria, España<br>
        <a href="https://lracloudops.com" style="color:#1A73E8;">lracloudops.com</a> ·
        <a href="mailto:info@lracloudops.com" style="color:#1A73E8;">info@lracloudops.com</a>
      </p>
    </div>
  </div>
</body>
</html>
"""

    try:
        params = {
            "from": "LRA CloudOps <info@lracloudops.com>",
            "to": [client_email],
            "subject": subject,
            "html": html_content,
        }

        email = resend.Emails.send(params)
        print(f"Report sent to {client_email} (ID: {email['id']})")
        return True

    except Exception as e:
        print(f"Failed to send email: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(description="LRA CloudOps Smart Scan")
    parser.add_argument("--repo", required=True, help="GitHub repo (org/repo or full URL)")
    parser.add_argument("--org", default="lra-cloud-ops", help="Default GitHub org if --repo has no '/'")
    parser.add_argument("--email", required=True, help="Client email")
    parser.add_argument("--name", required=True, help="Client name")
    args = parser.parse_args()

    print("\nLRA CloudOps Smart Scan")
    print(f"   Repo: {args.repo}")
    print(f"   Client: {args.name} <{args.email}>")
    print(f"   Time: {datetime.now(timezone.utc).isoformat()}\n")

    # A client-facing audit must be delivered, not silently printed to the runner log.
    if not os.environ.get("RESEND_API_KEY"):
        print("RESEND_API_KEY not set — refusing to run a client scan without report delivery.")
        sys.exit(1)

    # ── 1. Real scan — no fallback, no fabricated data ──────────
    try:
        scan_results = run_lra_scan(args.repo, org=args.org)
    except RuntimeError as e:
        print("\nSCAN FAILED — aborting. No report will be generated or sent to the client.")
        print(f"   Reason: {e}")
        sys.exit(1)

    print(f"Scan complete: verdict={scan_results.get('verdict', 'UNKNOWN')}")

    # ── 2. AI executive report, grounded only in real scan data ─
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY not set — cannot generate executive report. Aborting.")
        sys.exit(1)

    print("Generating executive report with AI...")
    try:
        executive_report = generate_executive_report(scan_results, args.name, args.email)
    except Exception as e:
        print(f"AI report generation failed: {e}")
        sys.exit(1)
    print("Report generated")

    # ── 3. Email delivery ─────────────────────────────────────
    print(f"Sending report to {args.email}...")
    success = send_report_email(args.name, args.email, args.repo, executive_report, scan_results)

    if success:
        print("\nSmart scan complete — report delivered!")
    else:
        print("\nReport generated but email failed to send.")
        print("\n--- REPORT ---")
        print(executive_report)
        sys.exit(1)


if __name__ == "__main__":
    main()
