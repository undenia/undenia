# Fuzzing

Fuzz targets for the strict line parser and the export verifier, run with
[cargo-fuzz](https://github.com/rust-fuzz/cargo-fuzz) (nightly toolchain):

```bash
cd spec/rust
cargo +nightly fuzz run parse_line -- -max_total_time=300
cargo +nightly fuzz run verify_export -- -max_total_time=300
```

The test vectors in `spec/vectors/*.jsonl` make a good seed corpus:

```bash
mkdir -p fuzz/corpus/verify_export && cp ../vectors/*.jsonl fuzz/corpus/verify_export/
```
