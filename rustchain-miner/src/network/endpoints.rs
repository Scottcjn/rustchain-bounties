//! API endpoint implementations for the RustChain node.

use super::RustChainClient;
use crate::attestation::{ReplayCache, NodeBoundAttestation, validate_attestation};
use serde::{Deserialize, Serialize};
use std::sync::Mutex;

/// Shared replay cache for the node's attestation validation.
#[derive(Debug, Default)]
pub struct AttestationState {
    pub replay_cache: Mutex<ReplayCache>,
}

#[derive(Debug, Deserialize)]
#[allow(dead_code)]
pub struct HealthResponse {
    pub ok: bool,
    pub version: Option<String>,
    pub uptime_secs: u64,
}

/// Payload for POST /attest/submit
#[derive(Debug, Deserialize)]
pub struct AttestSubmitPayload {
    pub node_id: String,
    pub nonce: u64,
    pub challenge: Vec<u8>, // must be 32 bytes
}

#[derive(Debug, Serialize)]
pub struct AttestSubmitResponse {
    pub accepted: bool,
    pub error: Option<String>,
}

impl RustChainClient {
    /// Handle POST /attest/submit with cross-node replay protection.
    pub fn handle_attest_submit(
        &self,
        state: &AttestationState,
        payload: AttestSubmitPayload,
    ) -> AttestSubmitResponse {
        let challenge_arr: [u8; 32] = match payload.challenge.try_into() {
            Ok(arr) => arr,
            Err(_) => {
                return AttestSubmitResponse {
                    accepted: false,
                    error: Some("Challenge must be exactly 32 bytes".into()),
                }
            }
        };

        let attestation = NodeBoundAttestation::new(payload.node_id.clone(), payload.nonce, challenge_arr);

        let mut cache = state.replay_cache.lock().unwrap();
        match validate_attestation(&mut cache, &payload.node_id, &attestation) {
            Ok(()) => AttestSubmitResponse { accepted: true, error: None },
            Err(e) => AttestSubmitResponse {
                accepted: false,
                error: Some(e),
            },
        }
    }
}
