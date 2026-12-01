# ecommerce-nextjs-mcp

A Python MCP server that:
- 📥 Reads your **Slack** channels & posts interactive **Approve / Reject** refund cards
- 🐙 Reads your **GitHub** repos (open issues + PRs + recent activity)
- 🗄️ Connects to your **eCommerce-nextjs MongoDB** database (orders, stock, refund requests)
- 📝 Writes a **dated Markdown report** to your Obsidian vault
- ⏰ Runs **automatically** every day at **10:00 AM** and **7:00 PM**
- 🤖 Answers questions on demand through **Antigravity / Claude Desktop / ChatGPT**

---

## 📁 Project Structure

```
eCommerce-nextjs-mcp/
├── src/
│   ├── config.py               ← loads all env vars
│   ├── server.py               ← FastMCP server (20 tools)
│   ├── scheduler.py            ← 10 AM + 7 PM APScheduler
│   ├── webhook_server.py       ← Slack Interactivity + Next.js chatbot HTTP bridge
│   ├── main.py                 ← entry point (server + scheduler + optional webhook)
│   └── tools/
│       ├── slack_tools.py      ← read channels + post/update refund approval cards
│       ├── github_tools.py     ← read issues, PRs, commits
│       ├── mongo_tools.py      ← MongoDB order/product lookup & store summary
│       ├── refund_tools.py     ← human-in-the-loop refund state machine
│       ├── obsidian_tools.py   ← write/read/search vault
│       └── report_builder.py   ← assemble + save Markdown report
├── tests/
│   └── test_refund_workflow.py ← unit tests (mocked MongoDB + Slack)
├── .env                        ← your secrets (never commit!)
├── .env.example                ← template
├── pyproject.toml
└── README.md
```

---

## 🚀 Setup

### 1 — Install `uv`
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 2 — Install dependencies
```bash
cd eCommerce-nextjs-mcp
uv pip install -e .
```

### 3 — Fill in `.env`
```bash
cp .env.example .env
# Then open .env and add your real tokens
```

**What you need:**
| Variable | Where to get it |
|----------|----------------|
| `SLACK_BOT_TOKEN` | https://api.slack.com/apps → OAuth & Permissions (`chat:write` + read scopes) |
| `SLACK_CHANNEL_IDS` | Slack web URL `...slack.com/app_redirect?channel=CXXXXXXXX` |
| `SLACK_SIGNING_SECRET` | Slack App → Basic Information → App Credentials (for Approve/Reject buttons) |
| `SLACK_REFUND_CHANNEL_ID` | Channel ID for refund approval cards (falls back to first `SLACK_CHANNEL_IDS`) |
| `GITHUB_TOKEN` | https://github.com/settings/tokens?type=beta |
| `OBSIDIAN_VAULT_PATH` | Path to your vault folder on disk |
| `MONGODB_URI` | MongoDB connection string from your `eCommerce-nextjs` project |
| `MONGODB_DB_NAME` | Database name (default: `ecommerce`) |
| `WEBHOOK_API_TOKEN` | Optional secret token (`openssl rand -hex 32`) for Next.js → webhook calls |

### 4 — Run (server + scheduler together)
```bash
uv run python -m src.main
```

### 5 — Or run just the MCP server (no scheduler)
```bash
uv run python -m src.server
```

### 6 — Run the Slack Interactivity & Chatbot Webhook Server
```bash
uv run python -m src.webhook_server
```
Or set `ENABLE_WEBHOOK_SERVER=true` in `.env` so `src.main` runs it automatically alongside the scheduler.

In your Slack App settings:
1. Ensure **Bot Token Scopes** includes `chat:write` (in addition to channel read scopes).
2. Enable **Interactivity & Shortcuts** → set **Request URL** to `https://<your-public-url>/slack/interactivity` (use `cloudflared` or `ngrok http 8081` in local dev).

---

## 🔄 Human-in-the-Loop Refund Flow (`eCommerce-nextjs` Chatbot)

1. User asks the `eCommerce-nextjs` chatbot for a refund.
2. Your chatbot backend calls `POST http://127.0.0.1:8081/api/refund-requests` (or an agent calls MCP tool `request_refund`):
   ```ts
   // Example inside your eCommerce-nextjs chatbot tool / API route
   const res = await fetch("http://127.0.0.1:8081/api/refund-requests", {
     method: "POST",
     headers: {
       "Content-Type": "application/json",
       Authorization: `Bearer ${process.env.MCP_WEBHOOK_API_TOKEN}`,
     },
     body: JSON.stringify({
       order_id: orderId,
       customer_email: userEmail,
       reason: refundReason,
       requested_by: "nextjs-chatbot",
     }),
   });
   const data = await res.json();
   // data.refund_executed === false, data.status === "pending_approval"
   ```
3. `ecommerce-nextjs-mcp` validates the order in MongoDB, creates a `pending_approval` document in `refund_requests`, and posts an interactive card to Slack with **Approve Refund** / **Reject Refund** buttons. The order is **not** refunded yet.
4. A human clicks **Approve Refund** in Slack → Slack calls `/slack/interactivity` → `ecommerce-nextjs-mcp` verifies the Slack signature, atomically updates `refund_requests.status = "approved"` and `orders.status = "refunded"` in MongoDB, and replaces the Slack buttons with an audit trail.
5. Your chatbot can check `GET /api/refund-requests/{refund_request_id}` (or MCP tool `get_refund_status`) to tell the customer once approved.

---

## 🤖 Connect to Antigravity / Claude Desktop

Add to your MCP config (`~/.config/antigravity/mcp.json` or Claude Desktop settings):

```json
{
  "mcpServers": {
    "ecommerce-nextjs-mcp": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/Users/mdmehedihassan/Projects/personal/eCommerce-nextjs-mcp",
        "python", "-m", "src.server"
      ]
    }
  }
}
```

---

## 🛠️ Available Tools (22 total)

| Tool | What it does |
|------|-------------|
| `server_health` | Check server status + configuration |
| `list_slack_channels` | List configured Slack channels |
| `get_slack_messages` | Read messages from one channel |
| `get_all_slack_messages` | Read all configured channels |
| `get_github_issues` | Get open/closed issues for a repo |
| `get_github_prs` | Get open/closed PRs for a repo |
| `get_github_activity` | Commits + new issues + merged PRs |
| `get_all_github_summary` | All repos at once |
| `generate_report_now` | Trigger a manual report immediately |
| `get_daily_report` | Read a saved report by date + period |
| `list_daily_reports` | List all saved reports |
| `search_obsidian_notes` | Full-text search across the vault |
| `get_vault_stats` | Vault file count + path info |
| `mongo_health` | Ping MongoDB + show collection counts |
| `lookup_order` | Look up orders by ID or customer email |
| `check_product_stock` | Search products or list low-stock items |
| `get_ecommerce_summary` | Recent orders, revenue, pending refunds |
| `request_refund` | Create pending refund in MongoDB + send Slack approval card |
| `get_refund_status` | Check approval status of a refund request |
| `list_refund_requests` | List pending/approved/rejected refund requests |
| `get_daily_sales_report` | Generate daily sales, top product/category, and refund analytics JSON |
| `send_daily_sales_report` | Generate and post the daily sales report card to Slack |

---

## 💬 Example Agent Queries

Once connected, ask your agent:
- *"What GitHub issues do I have open?"*
- *"Show me today's morning report"*
- *"What was discussed in Slack today?"*
- *"Are there any PRs ready to merge?"*
- *"Generate a report right now"*
- *"Search my Obsidian notes for 'authentication'"*
- *"List this week's reports"*

---

## 📝 Report Output (sample)

Reports are saved to your vault at:
```
{OBSIDIAN_VAULT_PATH}/Daily Reports/2026-11-30-morning.md
{OBSIDIAN_VAULT_PATH}/Daily Reports/2026-11-30-evening.md
```

Each report contains:
- **Slack Summary** — messages per channel
- **GitHub Issues** — all open issues with labels + age
- **GitHub PRs** — open PRs with approval status
- **Action Items** — auto-detected: bugs, PRs ready to merge

---

## ⚠️ Notes

- After creating the Slack bot, **invite it to each channel**: `/invite @YourBotName`
- GitHub fine-grained PAT: set **Issues** + **Pull requests** + **Metadata** to Read-only
- APScheduler is pinned to v3 (`<4`) — v4 has a different API
