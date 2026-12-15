//! Drive bounded, concurrent streams with deterministic messages and no external services.
use tokio::io::{self, AsyncReadExt, AsyncWriteExt};
use tokio::task::JoinSet;

const LANES: u64 = 32;
const FRAMES: u64 = 8192;
const BYTES: usize = 256;

async fn transfer(lane: u64) -> u64 {
    let (mut tx, mut rx) = io::duplex(4 * BYTES);
    let producer = tokio::spawn(async move {
        let mut frame = [lane as u8; BYTES];
        for i in 0..FRAMES {
            let id = lane * FRAMES + i;
            frame[..8].copy_from_slice(&id.to_le_bytes());
            frame[BYTES - 8..].copy_from_slice(&(!id).to_le_bytes());
            tx.write_all(&frame).await.unwrap();
        }
        tx.shutdown().await.unwrap();
    });
    let mut buf = [0; BYTES];
    let mut sum = 0;
    for i in 0..FRAMES {
        rx.read_exact(&mut buf).await.unwrap();
        let id = u64::from_le_bytes(buf[..8].try_into().unwrap());
        assert_eq!(id, lane * FRAMES + i);
        assert_eq!(&buf[8..BYTES - 8], &[lane as u8; BYTES - 16]);
        assert_eq!(&buf[BYTES - 8..], &(!id).to_le_bytes());
        sum += id;
    }
    assert_eq!(rx.read(&mut buf).await.unwrap(), 0);
    producer.await.unwrap();
    sum
}

#[tokio::main(flavor = "multi_thread", worker_threads = 2)]
async fn main() {
    let mut readers = JoinSet::new();
    for lane in 0..LANES {
        readers.spawn(transfer(lane));
    }
    let mut sum = 0;
    while let Some(result) = readers.join_next().await {
        sum += result.unwrap();
    }
    let total = LANES * FRAMES;
    assert_eq!(sum, total * (total - 1) / 2);
    println!("{total} frames, {} bytes, sum {sum}", total * BYTES as u64);
}
