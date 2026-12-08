// SPDX-License-Identifier: Apache-2.0

//! The shipped example configuration and policy are valid.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::Path;

use undenia_gateway::config::Config;
use undenia_gateway::policy::{Action, PolicyFile};

#[test]
fn example_config_and_policy_are_valid() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("examples");
    let cfg = Config::load(&dir.join("gateway.yaml")).unwrap();
    assert_eq!(cfg.upstreams.len(), 3);
    let policy = cfg.mcp.policy.unwrap();
    assert_eq!(policy.decide("github", "delete_repository"), Action::Deny);
    assert_eq!(
        policy.decide("filesystem", "write_file"),
        Action::RequireApproval
    );
    assert_eq!(policy.decide("filesystem", "move_file"), Action::Deny);
    let p = PolicyFile::load(&dir.join("policy.yaml")).unwrap();
    assert_eq!(p.decide("postgres", "query"), Action::RequireApproval);
}
