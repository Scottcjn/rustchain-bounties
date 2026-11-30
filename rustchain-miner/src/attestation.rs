//! Attestation logic for RustChain miner - node-bound nonce with replay protection.

use std::collections::VecDeque;
use std::time::{Duration, Instant};
use sha2::Sha256;
use sha2::Digest;

/// Maximum number of seen attestations to track per node.
const REPLAY_CACHE_SIZE: usize = 10_000;
/// TTL for attestation validity - prevents stale reuse.
const ATTESTATION_TTL: Duration = Duration::from_secs(300);

/// A nonced attestation bound to a specific node identity.
#[derive(Debug, Clone)]
pub struct NodeBoundAttestation {
    pub node_id: String,
    pub nonce: u64,
    pub challenge: [u8; 32],
    pub timestamp: Instant,
}

impl NodeBoundAttestation {
    pub fn new(node_id: String, nonce: u64, challenge: [u8; 32]) -> Self {
        Self {
            node_id,
            nonce,
            challenge,
            timestamp: Instant::now(),
        }
    }

    pub fn is_expired(&self) -> bool {
        self.timestamp.elapsed() > ATTESTATION_TTL
    }

    pub fn proof_hash(&self) -> [u8; 32] {
        let mut hasher = Sha256::new();
        hasher.update(self.node_id.as_bytes());
        hasher.update(&self.nonce.to_be_bytes());
        hasher.update(self.challenge);
        let result = hasher.finalize();
        let mut out = [0u8; 32];
        out.copy_from_slice(&result);
        out
    }
}

/// LRU replay cache to prevent cross-node attestation reuse.
#[derive(Debug, Default)]
pub struct ReplayCache {
    entries: VecDeque<(String, u64, [u8; 32])>, // (node_id, nonce, challenge_hash)
}

impl ReplayCache {
    pub fn new() -> Self {
        Self {
            entries: VecDeque::new(),
        }
    }

    /// Check if this attestation was already seen (replay attempt).
    pub fn contains(&self, node_id: &str, nonce: u64, challenge: &[u8; 32]) -> bool {
        self.entries.iter().any(|(n, non, ch)| {
            n == node_id && *non == nonce && ch == *challenge
        })
    }

    /// Record a newly accepted attestation.
    pub fn insert(&mut self, node_id: &str, nonce: u64, challenge: [u8; 32]) {
        self.entries
            .push_back((node_id.to_string(), nonce, challenge));
        if self.entries.len() > REPLAY_CACHE_SIZE {
            self.entries.pop_front();
        }
    }

    /// Remove expired entries to bound memory.
    pub fn prune_expired(&mut self, attestations: &[NodeBoundAttestation]) {
        let _ = attestations; // placeholder for TTL-based pruning
    }
}

/// Validate an incoming attestation submission.
pub fn validate_attestation(
    replay_cache: &mut ReplayCache,
    requester_node_id: &str,
    attestation: &NodeBoundAttestation,
) -> Result<(), String> {
    // 1. Reject if attestation is from a different node (cross-node replay)
    if attestation.node_id != requester_node_id {
        return Err(format!(
            "Replay rejected: attestation from node '{}' submitted by node '{}'",
            attestation.node_id, requester_node_id
        ));
    }

    // 2. Reject expired attestations
    if attestation.is_expired() {
        return Err("Attestation expired (TTL 5min)".to_string());
    }

    // 3. Reject known replays
    let mut challenge_hash = [0u8; 32];
    challenge_hash.copy_from_slice(&attestation.challenge);
    if replay_cache.contains(&attestation.node_id, attestation.nonce, &challenge_hash) {
        return Err(format!(
            "Duplicate attestation: node={} nonce={}",
            attestation.node_id, attestation.nonce
        ));
    }

    // 4. Record in replay cache
    replay_cache.insert(&attestation.node_id, attestation.nonce, attestation.challenge);

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cross_node_replay_rejected() {
        let mut cache = ReplayCache::new();
        let attestation = NodeBoundAttestation::new("node-A".into(), 42, [7u8; 32]);
        // Simulate node-B trying to submit node-A's attestation
        let result = validate_attestation(&mut cache, "node-B", &attestation);
        assert!(result.is_err());
        assert!(result.unwrap_err().contains("Replay rejected"));
    }

    #[test]
    fn test_duplicate_nonce_rejected() {
        let mut cache = ReplayCache::new();
        let attestation = NodeBoundAttestation::new("node-A".into(), 42, [7u8; 32]);
        assert!(validate_attestation(&mut cache, "node-A", &attestation).is_ok());
        // Same attestation again -> replay
        let result = validate_attestation(&mut cache, "node-A", &attestation);
        assert!(result.is_err());
        assert!(result.unwrap_err().contains("Duplicate"));
    }

    #[test]
    fn test_valid_attestation_accepted() {
        let mut cache = ReplayCache::new();
        let attestation = NodeBoundAttestation::new("node-A".into(), 99, [1u8; 32]);
        assert!(validate_attestation(&mut cache, "node-A", &attestation).is_ok());
    }
}
