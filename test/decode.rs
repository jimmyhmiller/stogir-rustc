// Extra end-to-end checks using a stream of reference-compressed test cases.
use brotli_decompressor::{brotli_decode, BrotliResult};
use std::io::Read;

fn size(input: &mut &[u8]) -> usize {
    let (bytes, rest) = input.split_at(4);
    *input = rest;
    u32::from_le_bytes(bytes.try_into().unwrap()) as usize
}

fn main() {
    let mut cases = Vec::new();
    std::io::stdin().read_to_end(&mut cases).unwrap();
    let mut input = cases.as_slice();
    while !input.is_empty() {
        let raw = size(&mut input);
        let n = size(&mut input);
        let expected = &input[..raw];
        let compressed = &input[raw..raw + n];
        input = &input[raw + n..];
        let mut buf = vec![0xa5; raw + 32];
        let full = brotli_decode(compressed, &mut buf[16..16 + raw]);
        assert!(matches!(full.result, BrotliResult::ResultSuccess));
        assert_eq!(full.decoded_size, expected.len());
        assert_eq!(expected, &buf[16..16 + raw]);
        assert!(buf[..16].iter().chain(&buf[16 + raw..]).all(|&x| x == 0xa5));

        // Compare the partial results with LLVM when either input or output
        // is too short. The suffix outside the output slice must stay intact.
        buf.fill(0x5a);
        let short = brotli_decode(compressed, &mut buf[..raw / 2]);
        assert!(buf[raw / 2..].iter().all(|&x| x == 0x5a));
        let truncated = brotli_decode(&compressed[..n / 2], &mut buf[..raw]);
        println!(
            "{raw} {n} {} {} {} {}",
            short.result as i32,
            short.decoded_size,
            truncated.result as i32,
            truncated.decoded_size
        );
    }
}
