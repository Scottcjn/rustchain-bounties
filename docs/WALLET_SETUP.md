```markdown
# RustChain Wallet Setup

## Where is my config?

RustChain has two install paths and they write the config to **different places**:

| How you installed | Config path | Written by |
|---|---|---|
| Hosted one-liner (`curl -fsSL https://rustchain.org/install.sh \| sh`) | `/opt/rustchain-miner/config.json` | `install.sh` |
| From this repo (`./setup.sh` or `./install-miner.sh`) | `~/.rustchain/config.json` | `setup.sh`, `install-miner.sh` |

Find it either way, without caring which installer you used:

```bash
cat /opt/rustchain-miner/config.json 2>/dev/null || cat ~/.rustchain/config.json
```

Your `wallet_id` is the `miner_id` / `wallet` value inside that file. Every
"open your config" step below works with whichever path the command above printed.

---

## Prerequisites

(Existing prerequisite content continues...)

## 1. Initializing Your Node

(Existing content continues...)

### 1.1 Loading Your Config

To open your config, run the portable command below — it will find the file
regardless of which installer you used:

```bash
cat /opt/rustchain-miner/config.json 2>/dev/null || cat ~/.rustchain/config.json
```

Your `wallet_id` is the `miner_id` / `wallet` value inside that file.

...

### 5.6 Wallet Recovery

If you need to recover your wallet, use the portable command below:

```bash
cat /opt/rustchain-miner/config.json 2>/dev/null || cat ~/.rustchain/config.json
```

The `wallet_id` you need is the `miner_id` / `wallet` value in the config above.

...

### 7. Troubleshooting

**Config not found?** The dual-path command below will locate your config
automatically:

```bash
cat /opt/rustchain-miner/config.json 2>/dev/null || cat ~/.rustchain/config.json
```

If neither path works, ensure you ran the correct installer for your setup.

...

### 8. Final Verification

Run the portable command to verify your config is readable:

```bash
cat /opt/rustchain-miner/config.json 2>/dev/null || cat ~/.rustchain/config.json
```

Your `wallet_id` should appear in the output. If you used the hosted installer,
the path is `/opt/rustchain-miner/config.json`; if you used the repo installer,
it's `~/.rustchain/config.json`.

...

## 9. Additional Resources

...
```
