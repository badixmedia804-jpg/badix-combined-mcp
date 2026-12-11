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
5. Verify: Connected + tools list mein **53 tools**
   (13 FreeLLMAPI + 40 editing; masalan `healthcheck` aur `probe_video`
   dono nazar aayen). Ek editing tool test call bhi kar lein.

## 5. Roz ka istemal
Codespace so jaye to: Codespace resume → `bash scripts/start.sh` →
port 3001 Public confirm → connector reconnect. Setup dobara nahi.

## 6. Heavy-AI tools (optional, user order 2026-12-11: saare 40 tools)
Tools list mein ab **53 tools** hain (13 + 40). 7 heavy-AI tools
(remove_background, isolate_vocals, clone_voice, generate_music,
generate_sfx, lip_sync, portrait_effect) chalane ke liye Codespace mein:
```bash
bash scripts/setup-heavy.sh   # kai GB, 20-60+ minute lag sakte hain
bash scripts/start.sh         # server restart
```
`lip_sync` ke liye `wav2lip_gan.pth` ko
`edit-tools/ai/checkpoints/` mein rakhna hoga. Heavy install ke baghair
ye 7 tools saaf error dete hain; baqi 46 tools normal chalte hain.
Agar Codespace purane commit par chal raha hai to pehle `git pull`
karke server restart karein, warna tools list 46 hi rahegi.
