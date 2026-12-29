// SPDX-License-Identifier: Apache-2.0

//! Windows system bindings. This is the only module with `unsafe` code:
//! every block calls a documented Win32 function with valid, live
//! arguments, and is annotated with a `// SAFETY:` comment.

#![allow(unsafe_code)]

pub mod acl;
pub mod cli;
pub mod control;
pub mod driver;
pub mod etw;
pub mod eventlog;
pub mod keyprov;
pub mod pipe;
pub mod procinfo;
pub mod run;
pub mod service;
pub mod util;
