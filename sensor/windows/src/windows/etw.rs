// SPDX-License-Identifier: Apache-2.0

//! Real-time ETW session over the kernel process, file and network
//! providers, feeding the [`Decoder`].

use std::sync::{Arc, Mutex};

use ferrisetw::parser::Parser;
use ferrisetw::provider::{EventFilter, Provider as EtwProvider};
use ferrisetw::trace::{stop_trace_by_name, TraceProperties, UserTrace};
use ferrisetw::{EventRecord, SchemaLocator, GUID};
use undenia_sensor_core::model::Observed;
use undenia_sensor_core::pipeline::CaptureSender;

use super::procinfo::SystemQuery;
use crate::decode::{self, Decoder, EtwRecord, Provider};
use crate::error::{Result, WinError};

const PROCESS: GUID = GUID::from_u128(0x22fb2cd6_0e7b_422b_a0c7_2fad1fd0e716);
const FILE: GUID = GUID::from_u128(0xedd08927_9cc4_4e65_b970_c2560fb5c289);
const NETWORK: GUID = GUID::from_u128(0x7dd42a49_5329_4832_8dfd_43d979153a88);

/// Adapts a `ferrisetw` record to the decoder.
struct Rec<'a> {
    r: &'a EventRecord,
    p: Parser<'a, 'a>,
    provider: Provider,
}

impl EtwRecord for Rec<'_> {
    fn provider(&self) -> Provider {
        self.provider
    }
    fn event_id(&self) -> u16 {
        self.r.event_id()
    }
    fn header_pid(&self) -> u32 {
        self.r.process_id()
    }
    fn filetime(&self) -> u64 {
        u64::try_from(self.r.raw_timestamp()).unwrap_or(0)
    }
    fn u32(&self, name: &str) -> Option<u32> {
        self.p
            .try_parse::<u32>(name)
            .ok()
            .or_else(|| self.p.try_parse::<u16>(name).ok().map(u32::from))
            .or_else(|| self.p.try_parse::<u8>(name).ok().map(u32::from))
    }
    fn u64(&self, name: &str) -> Option<u64> {
        self.p
            .try_parse::<u64>(name)
            .ok()
            .or_else(|| self.p.try_parse::<u32>(name).ok().map(u64::from))
    }
    fn string(&self, name: &str) -> Option<String> {
        self.p.try_parse::<String>(name).ok()
    }
    fn bytes(&self, name: &str) -> Option<Vec<u8>> {
        match self.p.try_parse::<std::net::IpAddr>(name).ok()? {
            std::net::IpAddr::V6(a) => Some(a.octets().to_vec()),
            std::net::IpAddr::V4(a) => Some(a.octets().to_vec()),
        }
    }
}

/// A running ETW session.
pub struct EtwSession {
    trace: Option<UserTrace>,
    decoder: Arc<Mutex<Decoder<SystemQuery>>>,
}

impl std::fmt::Debug for EtwSession {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EtwSession").finish_non_exhaustive()
    }
}

fn provider_of(g: GUID) -> Provider {
    if g == PROCESS {
        Provider::KernelProcess
    } else if g == FILE {
        Provider::KernelFile
    } else if g == NETWORK {
        Provider::KernelNetwork
    } else {
        Provider::Other
    }
}

impl EtwSession {
    /// Starts the session. A session with the same name left by a crashed
    /// instance is stopped first.
    pub fn start(
        name: &str,
        buffer_kib: u32,
        decoder: Decoder<SystemQuery>,
        sender: CaptureSender,
    ) -> Result<Self> {
        let _ = stop_trace_by_name(name);
        let decoder = Arc::new(Mutex::new(decoder));
        let callback = {
            let decoder = decoder.clone();
            move |record: &EventRecord, locator: &SchemaLocator| {
                let Ok(schema) = locator.event_schema(record) else {
                    sender.lost(1);
                    return;
                };
                let rec = Rec {
                    r: record,
                    p: Parser::create(record, &schema),
                    provider: provider_of(record.provider_id()),
                };
                let out = match decoder.lock() {
                    Ok(mut d) => d.decode(&rec),
                    Err(_) => return,
                };
                for (time, capture) in out {
                    if !sender.send(Observed { time, capture }) {
                        return;
                    }
                }
            }
        };
        let filter = |ids: &[u16]| EventFilter::ByEventIds(ids.to_vec());
        let process = EtwProvider::by_guid(PROCESS)
            .any(decode::KW_PROCESS)
            .add_filter(filter(decode::PROCESS_EVENTS))
            .add_callback(callback.clone())
            .build();
        let file = EtwProvider::by_guid(FILE)
            .any(decode::KW_FILE)
            .add_filter(filter(decode::FILE_EVENTS))
            .add_callback(callback.clone())
            .build();
        let network = EtwProvider::by_guid(NETWORK)
            .any(decode::KW_NETWORK)
            .add_filter(filter(decode::NETWORK_EVENTS))
            .add_callback(callback)
            .build();
        let props = TraceProperties {
            buffer_size: buffer_kib,
            ..Default::default()
        };
        let trace = UserTrace::new()
            .named(name.to_owned())
            .set_trace_properties(props)
            .enable(process)
            .enable(file)
            .enable(network)
            .start_and_process()
            .map_err(|e| WinError::Etw(format!("{e:?}")))?;
        Ok(Self {
            trace: Some(trace),
            decoder,
        })
    }

    /// Replaces the drive letter map.
    pub fn refresh_devices(&self, map: crate::paths::DeviceMap) {
        if let Ok(mut d) = self.decoder.lock() {
            if d.devices() != &map {
                d.set_devices(map);
            }
        }
    }

    /// Records the processes already running (start-up scan) so that agents
    /// started before the sensor are followed.
    pub fn seed(&self, procs: &[super::procinfo::RunningProcess], sender: &CaptureSender) {
        let Ok(mut d) = self.decoder.lock() else {
            return;
        };
        for p in procs {
            if let Some(exec) = d.preexisting(p.pid, Some(p.ppid), &p.image) {
                let _ = sender.send(Observed {
                    time: undenia_sensor_core::ids::now(),
                    capture: undenia_sensor_core::model::Capture::Exec(exec),
                });
            }
        }
    }

    /// Decoder counters.
    pub fn stats(&self) -> Option<decode::DecoderStats> {
        self.decoder.lock().ok().map(|d| d.stats)
    }

    /// Stops the session.
    pub fn stop(mut self) {
        if let Some(t) = self.trace.take() {
            if let Err(e) = t.stop() {
                tracing::warn!(error = ?e, "stopping the ETW session");
            }
        }
    }
}
