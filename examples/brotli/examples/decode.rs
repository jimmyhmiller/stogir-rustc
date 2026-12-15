//! Measure the decoder separately from record verification and process startup.
use brotli_decompressor::{brotli_decode, BrotliResult};
use std::hint::black_box;

const INPUT: &[u8] = include_bytes!("../src/records.br");
const TAG: &[u8] = b"Rust compiler benchmark, compressed record ";
const RECORD: usize = TAG.len() + 4 + 256;
const COUNT: usize = 2048;

// The Apple SDK declares this clock in _time.h.
const CLOCK_THREAD_CPUTIME_ID: u32 = 16;
extern "C" {
    fn clock_gettime_nsec_np(clock: u32) -> u64;
}

fn cpu_ns() -> u64 {
    unsafe { clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) }
}

fn check(output: &[u8]) {
    assert_eq!(output.len(), RECORD * COUNT);
    for (i, record) in output.chunks_exact(RECORD).enumerate() {
        assert_eq!(&record[..TAG.len()], TAG);
        let (number, payload) = record[TAG.len()..].split_at(4);
        assert_eq!(number, (i as u32).to_le_bytes());
        for (j, &b) in payload.iter().enumerate() {
            assert_eq!(b, (i + j) as u8);
        }
    }
}

fn decode(output: &mut [u8]) {
    let info = brotli_decode(INPUT, output);
    assert!(matches!(info.result, BrotliResult::ResultSuccess));
    assert_eq!(info.decoded_size, output.len());
}

fn main() {
    let mut output = vec![0; RECORD * COUNT];
    decode(&mut output);
    check(&output);
    output.fill(0);
    let start = cpu_ns();
    for _ in 0..256 {
        decode(&mut output);
        black_box(&output[..]);
    }
    let elapsed = cpu_ns() - start;
    check(&output);
    println!("{elapsed}");
}
