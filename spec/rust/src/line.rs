// SPDX-License-Identifier: Apache-2.0

//! Export lines (§7) and a bounded line reader for untrusted input.

use std::io::{self, BufRead};

use serde_json::Value;

use crate::checkpoint::Checkpoint;
use crate::error::{FormatError, Result};
use crate::event::Event;
use crate::json::{parse_strict, MAX_LINE_BYTES};

/// One line of an export.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Line {
    /// An event (no `type` member).
    Event(Event),
    /// A checkpoint (`"type": "checkpoint"`).
    Checkpoint(Checkpoint),
}

impl Line {
    /// Parses one untrusted line (without its terminator).
    pub fn parse(bytes: &[u8]) -> Result<Self> {
        let v = parse_strict(bytes)?;
        match &v {
            Value::Object(m) if m.contains_key("type") => {
                Checkpoint::from_value(v).map(Line::Checkpoint)
            }
            Value::Object(_) => Event::from_value(v).map(Line::Event),
            _ => Err(FormatError::Json("line must be a JSON object".into())),
        }
    }

    /// The canonical (JCS) form of the line.
    pub fn to_jcs(&self) -> Vec<u8> {
        match self {
            Line::Event(e) => e.to_jcs(),
            Line::Checkpoint(c) => c.to_jcs(),
        }
    }
}

/// A line read by [`LineReader`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RawLine {
    /// The line's bytes, without `\n` or a trailing `\r`.
    Line(Vec<u8>),
    /// The line exceeded the limit; its bytes were discarded.
    TooLong {
        /// Bytes seen before giving up (at least the limit + 1).
        len: usize,
    },
}

/// Reads `\n`-terminated lines without ever buffering more than `max` bytes
/// of one line. Line numbers start at 1.
pub struct LineReader<R> {
    inner: R,
    max: usize,
    line_no: u64,
    done: bool,
}

impl<R: BufRead> LineReader<R> {
    /// A reader with the default limit [`MAX_LINE_BYTES`].
    pub fn new(inner: R) -> Self {
        Self::with_limit(inner, MAX_LINE_BYTES)
    }

    /// A reader with a custom per-line limit.
    pub fn with_limit(inner: R, max: usize) -> Self {
        Self {
            inner,
            max,
            line_no: 0,
            done: false,
        }
    }

    fn read_one(&mut self) -> io::Result<Option<RawLine>> {
        let mut buf: Vec<u8> = Vec::new();
        let mut seen = 0usize;
        let mut any = false;
        loop {
            let avail = match self.inner.fill_buf() {
                Ok(b) => b,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            };
            if avail.is_empty() {
                self.done = true;
                break;
            }
            any = true;
            let (chunk, found_nl) = match avail.iter().position(|&b| b == b'\n') {
                Some(i) => (&avail[..i], true),
                None => (avail, false),
            };
            let take = chunk.len();
            if seen <= self.max {
                let room = (self.max + 1).saturating_sub(buf.len());
                buf.extend_from_slice(&chunk[..take.min(room)]);
            }
            seen = seen.saturating_add(take);
            let consumed = take + usize::from(found_nl);
            self.inner.consume(consumed);
            if found_nl {
                break;
            }
        }
        if !any {
            return Ok(None);
        }
        if buf.last() == Some(&b'\r') && seen <= self.max + 1 {
            buf.pop();
            seen -= 1;
        }
        if seen > self.max {
            return Ok(Some(RawLine::TooLong { len: seen }));
        }
        Ok(Some(RawLine::Line(buf)))
    }
}

impl<R: BufRead> Iterator for LineReader<R> {
    type Item = io::Result<(u64, RawLine)>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.done {
            return None;
        }
        match self.read_one() {
            Ok(Some(l)) => {
                self.line_no += 1;
                Some(Ok((self.line_no, l)))
            }
            Ok(None) => None,
            Err(e) => {
                self.done = true;
                Some(Err(e))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use std::io::BufReader;

    fn lines(input: &[u8], max: usize, cap: usize) -> Vec<(u64, RawLine)> {
        let r = BufReader::with_capacity(cap, input);
        LineReader::with_limit(r, max).map(|x| x.unwrap()).collect()
    }

    #[test]
    fn splits_and_limits() {
        for cap in [1, 2, 3, 7, 64] {
            let got = lines(b"ab\ncd\r\n\nxyzxyz\nlast", 4, cap);
            assert_eq!(
                got,
                vec![
                    (1, RawLine::Line(b"ab".to_vec())),
                    (2, RawLine::Line(b"cd".to_vec())),
                    (3, RawLine::Line(vec![])),
                    (4, RawLine::TooLong { len: 6 }),
                    (5, RawLine::Line(b"last".to_vec())),
                ],
                "cap={cap}"
            );
        }
        assert_eq!(lines(b"", 4, 8), vec![]);
        assert_eq!(lines(b"a\n", 4, 8), vec![(1, RawLine::Line(b"a".to_vec()))]);
        // exactly at the limit, with CRLF
        assert_eq!(
            lines(b"abcd\r\n", 4, 8),
            vec![(1, RawLine::Line(b"abcd".to_vec()))]
        );
        assert_eq!(
            lines(b"abcde\n", 4, 8),
            vec![(1, RawLine::TooLong { len: 5 })]
        );
    }

    struct Failing;
    impl io::Read for Failing {
        fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
            Err(io::Error::other("boom"))
        }
    }

    #[test]
    fn io_errors_surface_once() {
        let mut r = LineReader::new(BufReader::new(Failing));
        assert!(r.next().unwrap().is_err());
        assert!(r.next().is_none());
    }

    #[test]
    fn parse_lines() {
        assert!(matches!(Line::parse(b"[]"), Err(FormatError::Json(_))));
        assert!(Line::parse(br#"{"type":"x"}"#).is_err());
        assert!(Line::parse(br#"{"v":1}"#).is_err());
    }

    /// Fails once with `Interrupted`, then reads from `inner`.
    struct InterruptedOnce<'a> {
        interrupted: bool,
        inner: &'a [u8],
    }
    impl io::Read for InterruptedOnce<'_> {
        fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            if !self.interrupted {
                self.interrupted = true;
                return Err(io::ErrorKind::Interrupted.into());
            }
            self.inner.read(buf)
        }
    }

    #[test]
    fn interrupted_reads_are_retried() {
        let r = BufReader::new(InterruptedOnce {
            interrupted: false,
            inner: b"a\nb",
        });
        let got: Vec<_> = LineReader::new(r).map(|x| x.unwrap()).collect();
        assert_eq!(
            got,
            vec![
                (1, RawLine::Line(b"a".to_vec())),
                (2, RawLine::Line(b"b".to_vec()))
            ]
        );
    }

    #[test]
    fn line_to_jcs_is_the_canonical_form() {
        let text = br#"{"agent":{"id":"a","name":"n"},"data":{},"id":"0190f5b8-3a3c-7b1e-8000-000000000000","kind":"process.exit","prev":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA","sensor":"0190f5b8-3a3c-7b1e-8000-000000000001","seq":0,"time":"2026-01-01T00:00:00.000000000Z","v":1}"#;
        let line = Line::parse(text).unwrap();
        assert!(matches!(line, Line::Event(_)));
        assert_eq!(line.to_jcs(), text.to_vec());
    }
}
