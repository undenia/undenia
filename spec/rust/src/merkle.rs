// SPDX-License-Identifier: Apache-2.0

//! RFC 6962 Merkle trees for anchoring (§8).
//!
//! Leaves are the [`Checkpoint::anchor_leaf`] values of the anchored
//! checkpoints, in the order chosen by the platform. The tree hashes them
//! with the RFC 6962 leaf prefix `0x00` and node prefix `0x01`.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::bytes::Hash256;
use crate::checkpoint::Checkpoint;

/// Longest inclusion proof accepted (trees of up to 2^64 leaves).
pub const MAX_PROOF_LEN: usize = 64;

/// Why an inclusion proof was rejected.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Error)]
#[non_exhaustive]
pub enum MerkleError {
    /// `leaf_index >= tree_size`.
    #[error("leaf index outside the tree")]
    IndexOutOfRange,
    /// The proof has the wrong number of hashes for this index and size.
    #[error("proof has the wrong length")]
    BadProofLength,
    /// The recomputed root differs from the expected root.
    #[error("root mismatch")]
    RootMismatch,
}

/// `SHA-256(0x00 || data)`.
pub fn leaf_hash(data: &[u8]) -> Hash256 {
    let mut h = Sha256::new();
    h.update([0u8]);
    h.update(data);
    Hash256(h.finalize().into())
}

/// `SHA-256(0x01 || left || right)`.
pub fn node_hash(left: &Hash256, right: &Hash256) -> Hash256 {
    let mut h = Sha256::new();
    h.update([1u8]);
    h.update(left.0);
    h.update(right.0);
    Hash256(h.finalize().into())
}

/// Largest power of two strictly smaller than `n` (`n >= 2`).
fn split(n: usize) -> usize {
    let mut k = 1usize;
    while k << 1 < n {
        k <<= 1;
    }
    k
}

/// Merkle Tree Hash of the leaf inputs (RFC 6962 §2.1).
pub fn root<T: AsRef<[u8]>>(leaves: &[T]) -> Hash256 {
    match leaves {
        [] => Hash256(Sha256::digest([]).into()),
        [one] => leaf_hash(one.as_ref()),
        _ => {
            let k = split(leaves.len());
            node_hash(&root(&leaves[..k]), &root(&leaves[k..]))
        }
    }
}

/// Audit path for leaf `index` (RFC 6962 §2.1.1), or `None` if out of range.
pub fn inclusion_proof<T: AsRef<[u8]>>(leaves: &[T], index: usize) -> Option<Vec<Hash256>> {
    if index >= leaves.len() {
        return None;
    }
    let mut path = Vec::new();
    path_rec(leaves, index, &mut path);
    Some(path)
}

fn path_rec<T: AsRef<[u8]>>(leaves: &[T], m: usize, out: &mut Vec<Hash256>) {
    if leaves.len() <= 1 {
        return;
    }
    let k = split(leaves.len());
    if m < k {
        path_rec(&leaves[..k], m, out);
        out.push(root(&leaves[k..]));
    } else {
        path_rec(&leaves[k..], m - k, out);
        out.push(root(&leaves[..k]));
    }
}

/// Verifies that `leaf_data` is leaf `leaf_index` of a tree of `tree_size`
/// leaves with the given root (RFC 9162 §2.1.3.2).
pub fn verify_inclusion(
    leaf_data: &[u8],
    leaf_index: u64,
    tree_size: u64,
    proof: &[Hash256],
    expected_root: &Hash256,
) -> Result<(), MerkleError> {
    if leaf_index >= tree_size {
        return Err(MerkleError::IndexOutOfRange);
    }
    if proof.len() > MAX_PROOF_LEN {
        return Err(MerkleError::BadProofLength);
    }
    let mut fnode = leaf_index;
    let mut snode = tree_size - 1;
    let mut r = leaf_hash(leaf_data);
    for p in proof {
        if snode == 0 {
            return Err(MerkleError::BadProofLength);
        }
        if fnode & 1 == 1 || fnode == snode {
            r = node_hash(p, &r);
            if fnode & 1 == 0 {
                while fnode & 1 == 0 && fnode != 0 {
                    fnode >>= 1;
                    snode >>= 1;
                }
            }
        } else {
            r = node_hash(&r, p);
        }
        fnode >>= 1;
        snode >>= 1;
    }
    if snode != 0 {
        return Err(MerkleError::BadProofLength);
    }
    if &r != expected_root {
        return Err(MerkleError::RootMismatch);
    }
    Ok(())
}

/// Root of the anchoring tree over `checkpoints`, in the given order.
pub fn anchor_root(checkpoints: &[Checkpoint]) -> Hash256 {
    let leaves: Vec<Hash256> = checkpoints.iter().map(Checkpoint::anchor_leaf).collect();
    root(&leaves)
}

/// Proof that a checkpoint is included in an anchored tree.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InclusionProof {
    /// Position of the leaf.
    pub leaf_index: u64,
    /// Number of leaves in the tree.
    pub tree_size: u64,
    /// Audit path, leaf to root.
    pub path: Vec<Hash256>,
    /// Root of the tree.
    pub root: Hash256,
}

impl InclusionProof {
    /// Builds the proof for checkpoint `index` of `checkpoints`.
    pub fn for_checkpoint(checkpoints: &[Checkpoint], index: usize) -> Option<Self> {
        let leaves: Vec<Hash256> = checkpoints.iter().map(Checkpoint::anchor_leaf).collect();
        let path = inclusion_proof(&leaves, index)?;
        Some(Self {
            leaf_index: index as u64,
            tree_size: leaves.len() as u64,
            path,
            root: root(&leaves),
        })
    }

    /// Verifies that `checkpoint` is in the tree with root `self.root`.
    /// The caller must separately check that the root was anchored.
    pub fn verify(&self, checkpoint: &Checkpoint) -> Result<(), MerkleError> {
        verify_inclusion(
            checkpoint.anchor_leaf().as_bytes(),
            self.leaf_index,
            self.tree_size,
            &self.path,
            &self.root,
        )
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    fn hex(h: &Hash256) -> String {
        h.to_hex()
    }

    /// Leaves and roots from the RFC 6962 reference implementation tests.
    fn rfc6962_leaves() -> Vec<Vec<u8>> {
        vec![
            vec![],
            vec![0x00],
            vec![0x10],
            vec![0x20, 0x21],
            vec![0x30, 0x31],
            vec![0x40, 0x41, 0x42, 0x43],
            vec![0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57],
            (0x60u8..=0x6f).collect(),
        ]
    }

    const ROOTS: [&str; 8] = [
        "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
        "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
        "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
        "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
        "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
        "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
        "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
        "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
    ];

    #[test]
    fn rfc6962_roots() {
        let leaves = rfc6962_leaves();
        assert_eq!(
            hex(&root::<Vec<u8>>(&[])),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        for n in 1..=8 {
            assert_eq!(hex(&root(&leaves[..n])), ROOTS[n - 1], "n={n}");
        }
    }

    #[test]
    fn all_proofs_verify() {
        let leaves = rfc6962_leaves();
        for n in 1..=leaves.len() {
            let r = root(&leaves[..n]);
            for i in 0..n {
                let p = inclusion_proof(&leaves[..n], i).unwrap();
                verify_inclusion(&leaves[i], i as u64, n as u64, &p, &r).unwrap();
                // wrong index
                if n > 1 {
                    let j = (i + 1) % n;
                    assert!(verify_inclusion(&leaves[i], j as u64, n as u64, &p, &r).is_err());
                }
                // truncated / extended proof
                if !p.is_empty() {
                    assert!(verify_inclusion(&leaves[i], i as u64, n as u64, &p[1..], &r).is_err());
                }
                let mut longer = p.clone();
                longer.push(Hash256::ZERO);
                assert!(verify_inclusion(&leaves[i], i as u64, n as u64, &longer, &r).is_err());
            }
            assert!(inclusion_proof(&leaves[..n], n).is_none());
        }
        // Known audit path from the RFC 6962 reference tests: leaf 0 of 8.
        let p = inclusion_proof(&leaves, 0).unwrap();
        let hp: Vec<String> = p.iter().map(hex).collect();
        assert_eq!(
            hp,
            vec![
                "96a296d224f285c67bee93c30f8a309157f0daa35dc5b87e410b78630a09cfc7",
                "5f083f0a1a33ca076a95279832580db3e0ef4584bdff1f54c8a360f50de3031e",
                "6b47aaf29ee3c2af9af889bc1fb9254dabd31177f16232dd6aab035ca39bf6e4",
            ]
        );
    }

    #[test]
    fn rejects_bad_inputs() {
        let r = root(&[b"a"]);
        assert_eq!(
            verify_inclusion(b"a", 1, 1, &[], &r),
            Err(MerkleError::IndexOutOfRange)
        );
        assert_eq!(
            verify_inclusion(b"b", 0, 1, &[], &r),
            Err(MerkleError::RootMismatch)
        );
        verify_inclusion(b"a", 0, 1, &[], &r).unwrap();
        let long = vec![Hash256::ZERO; MAX_PROOF_LEN + 1];
        assert_eq!(
            verify_inclusion(b"a", 0, u64::MAX, &long, &r),
            Err(MerkleError::BadProofLength)
        );
        // A proof of exactly MAX_PROOF_LEN hashes is processed, not refused
        // for its length: 64 levels fit a tree of u64::MAX leaves.
        let max = vec![Hash256::ZERO; MAX_PROOF_LEN];
        assert_eq!(
            verify_inclusion(b"a", 0, u64::MAX, &max, &r),
            Err(MerkleError::RootMismatch)
        );
    }
}
