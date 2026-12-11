# Deploy — repo public karna + Claude connector replace karna

User order (2026-12-11): naya repo **PUBLIC** ho, aur Claude par ye
combined server **GitHub MCP ki jagah** connect ho. Maujooda GitHub MCP
connector (13 tools, Connected verified) tab tak rehne dein jab tak
combined wala verify na ho jaye — pehle naya tayyar, phir replace.

## 1. Repo create (browser, account badixmedia804-jpg)
1. github.com/new — Repository name: `badix-combined-mcp`
2. Visibility: **Public** (lazmi)
3. README/.gitignore/license add NA karein (khali repo)
4. Create repository

## 2. Push (is machine se, repo bante hi)
```bash
cd ~/workspace/badix-combined-mcp
GIT_SSH_COMMAND=~/workspace/tools/git-ssh-proxy.sh git push -u origin main
GIT_SSH_COMMAND=~/workspace/tools/git-ssh-proxy.sh git ls-remote origin HEAD
```
Remote HEAD local commit se match kare to push verified. GitHub par repo
page khol kar **Public** badge bhi confirm karein.

## 3. Codespace (naye repo se)
1. Repo page → Code → Codespaces → Create codespace on main
2. Terminal:
   ```bash
   bash scripts/setup.sh
   bash scripts/start.sh
   ```
3. Ports tab → port **3001** → Visibility **Public**
4. Port 3002 forward karke FreeLLMAPI dashboard kholein → Keys →
   unified API key copy karein + **MCP / Agent compatibility enable** karein

## 4. Claude connector replace (claude.ai, badixmedia804@gmail.com)
1. Settings → Connectors → "Github MCP"
2. Agar URL edit ho sakta hai: URL badal kar
   `https://<codespace-name>-3001.app.github.dev/mcp` kar dein
   (auth: naye gateway ki unified key, Bearer)
3. Agar URL edit nahi hota: purana connector remove karke naya custom
   connector isi URL + key ke saath add karein (Free plan = 1 slot)
4. Permission prompt aaye to "Always allow"
5. Verify: Connected + tools list mein **46 tools**
   (13 FreeLLMAPI + 33 editing; masalan `healthcheck` aur `probe_video`
   dono nazar aayen). Ek editing tool test call bhi kar lein.

## 5. Roz ka istemal
Codespace so jaye to: Codespace resume → `bash scripts/start.sh` →
port 3001 Public confirm → connector reconnect. Setup dobara nahi.
