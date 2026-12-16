# Prompt: deploy to a cloud server

Copy the text in the box into a coding agent such as Claude Code. Run the agent on a computer that can reach the server over SSH, or on the server itself. Replace the five values at the top first. **Do not put API keys in the prompt**; you type them into a file on the server yourself.

Before you start, you need a Linux server (2 CPUs, 4 GB memory), a domain name you control, this repository on GitHub, and your OpenRouter and Groq keys.

```text
Deploy my browser agent to a cloud server and prove that it works through MCP.

MY VALUES
- Repository: https://github.com/TheCoder30ec4/browser-agent.git
- Server: ssh YOUR_USER@YOUR_SERVER_IP
- Domain: browser.example.com
- My public IP address, for the dashboard: 203.0.113.7
- Cloud provider: AWS / Google Cloud / Azure / DigitalOcean / Hetzner / other

WHAT IT IS
The repository has a compose.yaml with three containers: browser (Chromium), agent (dashboard and MCP server)
and caddy (HTTPS). Read README.md section 11 and compose.yaml first, and follow them. Do not redesign the setup.

RULES
- Never ask me to paste an API key into this chat, and never print .env, keys or the Authorization header. I type
  the keys into .env on the server myself.
- Ask me before you: change firewall or cloud settings, install system packages, change DNS, create anything that
  costs money, or delete anything. Say exactly what will change.
- Do not publish port 8766 or 9222. Only 80 and 443 may be public, and SSH only from my address.
- Do not weaken the checks in compose.yaml, deploy/ or the code to get past a problem. Tell me about it instead.
- If other services already run on this server or use ports 80 or 443, stop and tell me.

STEPS
1. Check the server: Linux version, processor type, free memory (4 GB in total) and disk (10 GB free), what
   listens on ports 80 and 443, and whether Docker Engine and the Compose plugin are installed. Report it. If Docker
   is missing, ask, then install it from Docker's official package repository.
2. Check that the domain's A record points to the server. If not, tell me the exact record to create and wait. If
   there is an AAAA record, it must point to this server too, or be removed.
3. Check that ports 80 and 443 are reachable from the internet, in both the server's firewall and the provider's. Do
   not lock out SSH.
4. Block the cloud metadata address for the containers where the provider allows it. On AWS: require IMDSv2 with a
   hop limit of 1. Check that the server has no cloud role or service account with permissions it does not need.
5. Clone the repository into ~/browser-agent. If it is private, use a read-only deploy key. Copy .env.example to .env
   and run chmod 600 .env. Set these lines yourself:
     BRAIN_MODEL=groq/openai/gpt-oss-20b
     RESULT_MODEL=qwen/qwen4-35b-a3b
     JEV_DOMAIN=<my domain>
     DASHBOARD_ALLOW=<my public IP address>/32
   Then give me the command to open .env on the server, and wait while I fill in JEV_API_KEY (OpenRouter) and
   GROQ_API_KEY. Afterwards check that both lines are filled in, without showing their values.
6. Run: docker compose up -d --build
   Wait until browser and agent are healthy and caddy is running. If something fails, read the logs and fix the cause.
7. Run: docker compose exec agent jev check
   The brain, result and jev lines must all answer.
8. Test from outside the server:
     https://<domain>/mcp without a key returns 401
     http://<domain>/ redirects to https
     the certificate is valid
     ports 8766 and 9222 do not answer
     the dashboard returns 403 from an address that is not mine, if you can test that
9. Restart the agent and have me get the sign-in link myself by running this on the server:
     docker compose restart agent && sleep 5 && docker compose logs agent --tail 2
   It works once, for 10 minutes. I sign in and create an API key in the dashboard. I keep the key to myself.
10. Have me run this from my own clone of the repository. It asks for the key and runs one small task:
     uv run python scripts/mcp_check.py https://<domain>/mcp
   It must print "screenshot: OK" and end with PASS. Start one more task and check that the dashboard shows a red Live
   badge while it runs. Also check that the task and its cost for each API appear under "Usage and cost".
11. Reboot the server, with my permission, and check that all three containers come back by themselves.

FINISH WITH
- What you changed on the server and at the provider.
- The result of every check in steps 7 to 11. Say clearly what you could not test.
- The command that connects Claude Code, with a placeholder for the key:
    claude mcp add --transport http browser-agent https://<domain>/mcp --header "Authorization: Bearer jev_..."
- How to update, back up and stop it.
- A reminder to set spending limits at OpenRouter and Groq.
```
