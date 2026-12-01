# storepilot-mcp

A stateless Python MCP server & HTTP bridge that:
- 📥 Reads **Slack** channels, posts interactive **Approve / Reject** refund cards, and posts **Daily Sales Reports**
- 🐙 Reads **GitHub** repos (open issues + PRs + recent activity)
- 🗄️ Connects to your **eCommerce-nextjs MongoDB** database (`nextjs-ecom` — orders, stock, categories, refund requests)
- 🤖 Answers questions on demand through **Antigravity / Claude Desktop / ChatGPT / n8n**

---

## 📁 Project Structure

```
storepilot-mcp/
├── src/
│   ├── config.py                  ← loads all env vars
│   ├── server.py                  ← FastMCP server (17 tools)
│   ├── webhook_server.py          ← Slack Interactivity/Commands + Next.js & n8n HTTP bridge
│   └── tools/
│       ├── slack_tools.py         ← read channels + post/update refund & sales cards
│       ├── github_tools.py        ← read issues, PRs, commits
│       ├── mongo_tools.py         ← MongoDB order/product lookup & store summary
│       ├── refund_tools.py        ← human-in-the-loop refund state machine
│       └── sales_report_tools.py  ← daily sales, category, product & refund analytics
├── tests/
│   ├── test_refund_workflow.py    ← unit tests for refunds & MCP server
│   └── test_sales_report.py       ← unit tests for daily sales reports & Slack triggers
├── .env                           ← your secrets (never commit!)
├── .env.example                   ← template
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
cd storepilot-mcp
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
| `SLACK_BOT_TOKEN` | https://api.slack.com/apps → OAuth & Permissions (`chat:write`, `commands`, read scopes) |
| `SLACK_CHANNEL_IDS` | Slack web URL `...slack.com/app_redirect?channel=CXXXXXXXX` |
| `SLACK_SIGNING_SECRET` | Slack App → Basic Information → App Credentials (for Slack HTTP callbacks) |
| `SLACK_APP_TOKEN` | Optional `xapp-...` (`connections:write`) for local Socket Mode |
| `SLACK_REFUND_CHANNEL_ID` | Channel ID for refund approval cards |
| `SLACK_SALES_REPORT_CHANNEL_ID` | Channel ID for daily sales report cards |
| `GITHUB_TOKEN` | https://github.com/settings/tokens?type=beta |
| `MONGODB_URI` | MongoDB connection string from your `eCommerce-nextjs` project |
| `MONGODB_DB_NAME` | Database name (default: `nextjs-ecom`) |
| `WEBHOOK_API_TOKEN` | Bearer token (`openssl rand -hex 32`) for Next.js & n8n calls |

### 4 — Run the MCP Server (stdio)
```bash
uv run python -m src.server
```

### 5 — Run the Slack & HTTP Bridge Server (includes `/mcp` over HTTP)
```bash
uv run python -m src.webhook_server
```

---

## ☁️ Free HTTPS Deployment (Vercel & Render)

Both platforms deploy automatically on every push to GitHub `main` (no credit card required):

### Option A — Vercel (Recommended: No 15-min Sleep)
- Uses [api/index.py](api/index.py), [vercel.json](vercel.json), and [requirements.txt](requirements.txt).
- Import your GitHub repo on **https://vercel.com/new**, add the env vars from `.env.example`, and deploy.

### Option B — Render (Docker Web Service)
- Uses [Dockerfile](Dockerfile) and [render.yaml](render.yaml).
- Connect your GitHub repo on **https://dashboard.render.com** (Web Service → Docker → Free plan), add env vars, and deploy.
- Tip: Render's free tier sleeps after 15 min idle; ping `/health` every 10–14 min via UptimeRobot if you want Slack buttons to stay instant.

Connect HTTPS clients to `https://<your-deployed-domain>/mcp` with `Authorization: Bearer <WEBHOOK_API_TOKEN>`.

---

## 🔄 Human-in-the-Loop Refund Flow (`eCommerce-nextjs` Chatbot)

1. User asks the `eCommerce-nextjs` chatbot or `/orders/[id]` page for a refund.
2. Next.js calls `POST http://127.0.0.1:8081/api/refund-requests` (with `Authorization: Bearer <WEBHOOK_API_TOKEN>`).
3. `storepilot-mcp` validates the order in MongoDB, creates a `pending_approval` document in `refund_requests`, and posts an interactive card to Slack with **Approve Refund** / **Reject Refund** buttons. The order is **not** refunded yet.
4. A human clicks **Approve Refund** in Slack → `storepilot-mcp` atomically updates `refund_requests.status = "approved"` and `orders.status = "refunded"` in MongoDB, and replaces the Slack buttons with an audit trail.
5. `eCommerce-nextjs` notifies the customer inside the Vercel AI SDK chatbot via `/api/refunds/updates`.

---

## 📊 Daily Sales Reports (Slack & n8n)

- **Slack Slash Command**: `/sales-report` (`today`, `yesterday`, or `YYYY-MM-DD`) via `POST /slack/commands` or Socket Mode.
- **Slack Button**: Click **🔄 Generate Latest Report** on any posted report card.
- **n8n Cron (11:59 PM)**:
  - `GET /api/reports/daily-sales?date=YYYY-MM-DD` (JSON analytics)
  - `POST /api/reports/daily-sales` (generate & post Slack card)

---

## 🤖 Connect to Antigravity / Claude Desktop

Add to your MCP config (`~/.config/antigravity/mcp.json` or Claude Desktop settings):

```json
{
  "mcpServers": {
    "storepilot-mcp": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/Users/mdmehedihassan/Projects/personal/storepilot-mcp",
        "python", "-m", "src.server"
      ]
    }
  }
}
```

---

## 🛠️ Available Tools (17 total)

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

## ⚠️ Notes

- After creating the Slack bot, **invite it to each channel**: `/invite @YourBotName`
- GitHub fine-grained PAT: set **Issues** + **Pull requests** + **Metadata** to Read-only
