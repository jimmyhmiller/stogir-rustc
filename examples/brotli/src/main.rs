// A full decode through the public library. Each record contains a changing
// integer, shared text, and a binary field spanning all 256 byte values.
use brotli_decompressor::{brotli_decode, BrotliResult};

const INPUT: &[u8] = include_bytes!("records.br");
const TAG: &[u8] = b"Rust compiler benchmark, compressed record ";
const RECORD: usize = TAG.len() + 4 + 256;
const COUNT: usize = 2048;

fn main() {
    let mut output = vec![0; RECORD * COUNT];
    let mut checksum = 0u64;
    for _ in 0..16 {
        let info = brotli_decode(INPUT, &mut output);
        assert!(matches!(info.result, BrotliResult::ResultSuccess));
        assert_eq!(info.decoded_size, output.len());
        for (i, record) in output.chunks_exact(RECORD).enumerate() {
            assert_eq!(&record[..TAG.len()], TAG);
            let (number, payload) = record[TAG.len()..].split_at(4);
            assert_eq!(number, (i as u32).to_le_bytes());
            for (j, &b) in payload.iter().enumerate() {
                assert_eq!(b, (i + j) as u8);
                checksum = checksum.rotate_left(5).wrapping_add(b as u64);
            }
        }
    }
    println!("{} records, {} bytes, {checksum:016x}", COUNT, output.len());
}
