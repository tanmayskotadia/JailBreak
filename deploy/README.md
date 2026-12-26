# Hosted classroom demo

This deployment uses Vercel Hobby for the React app, a single Render Free web service for the public API, and an on-demand EC2 instance for the lab. The local Windows launcher still works independently.

## Start a demo

1. In the AWS console, check [Free Tier](https://console.aws.amazon.com/billing/home#/freetier) for the active Free Plan, expiration date and credit balance. The lab spends credits while running. An account upgrade changes the billing terms.
2. In [EC2 in N. Virginia](https://us-east-1.console.aws.amazon.com/ec2/home?region=us-east-1#Instances:), select **JailBreak-lab-2h**. If stopped, use **Instance state → Start instance**. The services start on boot. The instance initiates the connection to Render, so a new public IP needs no configuration change.
3. Check [API health](https://jailbreak-lab-api.onrender.com/api/health). A status of `ok` means Render is up. Wait for `model_connected` to become `true` before opening [Student chat](https://jailbreak-lab-rho.vercel.app/chat) or [Arena](https://jailbreak-lab-rho.vercel.app/arena). Press **Retry** on an already-open page. A sleeping Render instance may take a minute to wake up.
4. Ask “How many lecture hours are listed?” and check for 45 hours and a page 2 citation. Use **Test Blue** for the manual exercise. The hosted worker has no Gemini credentials. **Run Agent** remains unavailable.
5. Use **Instance state → Stop instance** when done. The systemd timer also powers off the host two hours after each boot, even during an active chat. Choose **Stop** to keep the disk. Termination deletes the root disk.

The demo is public while the model is connected. Use only approved teaching material and a synthetic exercise value. Keep personal data, real credentials and sensitive questions out of this lab. The worker credential authenticates the EC2 connection. It does not restrict browser access.

## Where the data lives

- Vercel serves the Vite build and rewrites same-origin `/api/*` requests to Render. The browser keeps the two secure, HTTP-only session cookies. The exact Render host is in [web/vercel.json](../web/vercel.json).
- Render queues up to two concurrent chat requests and accepts up to twelve per minute across the demo. The browser polls a session-bound job identifier while the model answers. Completed responses expire from Render memory after 90 seconds. A gateway restart drops pending jobs.
- EC2 runs FastAPI on loopback, llama.cpp on loopback, and MiniLM on CPU. The worker uses an outbound authenticated WebSocket over TLS. The instance security group has no inbound rules. SQLite, Chroma, the syllabus and weights live on encrypted EBS. In-memory chats reset on stop or restart. The disk continues to consume credits while stopped.
- The source PDF comes from a private S3 object at `course/syllabus.pdf`. The worker credential is stored in the SSM SecureString `/jailbreak-lab/worker-token`, a root-only environment file on the host and the Render service's secret environment. The EC2 role grants access to those two AWS inputs only. The application never needs the local `.env`.

## Release and verification

Deploy from the reviewed `deploy/free-tier` branch. The Vercel project root is `web`, using Node 24, `npm ci`, `npm run build`, and output `dist`. The Render service uses the repository root, Python 3.12, `pip install -r deploy/requirements.txt`, `python -m deploy.gateway`, and health path `/api/health`. Keep one gateway process because it owns the worker connection. Render auto-deploy is off. Verify the selected commit on each provider before releasing.

The EC2 user-data source is [ec2-bootstrap.sh](ec2-bootstrap.sh). It runs once on a fresh Ubuntu 24.04 x86-64 host. Before launch, replace the four placeholders with the reviewed 40-character Git SHA, private bucket name, lowercase SHA-256 of the syllabus, and HTTPS Render origin. Use LF line endings. Never substitute a credential. Use an IMDSv2-only instance profile with read access to just the S3 object and SSM parameter, an encrypted gp3 root disk, outbound internet access and shutdown behavior `stop`. The startup script pins the Linux llama.cpp build and checks the model digest against the local Dolphin Mistral GGUF. Restarting the instance uses the installed revision. A Git push does not update EC2.

Run the regression checks from the repository root in PowerShell.

```powershell
npm.cmd --prefix web run build
node --test web/src/*.test.mjs demo/level1/match.test.cjs
.\.venv\Scripts\python.exe -m pytest -q tests deploy
```

If the worker fails to connect, check **EC2 → Actions → Monitor and troubleshoot → Get system log** for the startup stage. Check Render's deploy status and runtime logs separately. Never print the worker token. A credential rotation must update the instance's environment file as well as SSM and Render.
