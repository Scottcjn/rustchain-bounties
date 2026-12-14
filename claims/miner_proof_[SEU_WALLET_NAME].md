# Bounty Claim: RustChain Miner #51

## Miner Details
- **Wallet Name:** [SEU_WALLET_NAME]
- **Hardware Spec:** [MODELO DO CPU]
- **Timestamp:** [DATA ATUAL]

## Verification Logs

### 1. Wallet Balance Output
```bash
curl -sk "https://50.28.86.131/wallet/balance?miner_id=[SEU_WALLET_NAME]"
# OUTPUT ESPERADO:
{"miner_id": "[SEU_WALLET_NAME]", "balance": [VALOR_RTC], "epochs_mined": [NUMERO]}
```

### 2. Active Miner List Output
```bash
curl -sk "https://50.28.86.131/api/miners" | grep [SEU_WALLET_NAME]
# OUTPUT ESPERADO:
{"miner_id": "[SEU_WALLET_NAME]", "status": "active", "last_attestation": "[TIMESTAMP]"}
```

## Declaration
I confirm that this miner is running on bare-metal hardware and not within a virtualized environment. I have maintained uptime for 7 consecutive days as per the bounty requirements.
