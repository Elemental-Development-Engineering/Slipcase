//! SHA-256, FIPS 180-4 sections 5 and 6.2. Bundle images are hashed in bounded memory.
use std::io::{self, BufReader, Read};

const INITIAL: [u32; 8] = [
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
];
#[rustfmt::skip]
const K: [u32; 64] = [
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
];
fn compress(h: &mut [u32; 8], block: &[u8; 64]) {
    let mut w = [0u32; 64];
    for (word, bytes) in w.iter_mut().zip(block.as_chunks::<4>().0) {
        *word = u32::from_be_bytes(*bytes);
    }
    for t in 16..64 {
        let x = w[t - 15];
        let y = w[t - 2];
        let s0 = x.rotate_right(7) ^ x.rotate_right(18) ^ (x >> 3);
        let s1 = y.rotate_right(17) ^ y.rotate_right(19) ^ (y >> 10);
        w[t] = w[t - 16]
            .wrapping_add(s0)
            .wrapping_add(w[t - 7])
            .wrapping_add(s1);
    }
    let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = *h;
    for (k, word) in K.iter().zip(w) {
        let sum1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
        let ch = (e & f) ^ (!e & g);
        let t1 = hh
            .wrapping_add(sum1)
            .wrapping_add(ch)
            .wrapping_add(*k)
            .wrapping_add(word);
        let sum0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
        let maj = (a & b) ^ (a & c) ^ (b & c);
        let t2 = sum0.wrapping_add(maj);
        [a, b, c, d, e, f, g, hh] = [t1.wrapping_add(t2), a, b, c, d.wrapping_add(t1), e, f, g];
    }
    for (v, add) in h.iter_mut().zip([a, b, c, d, e, f, g, hh]) {
        *v = v.wrapping_add(add);
    }
}
pub fn digest(reader: impl Read) -> io::Result<String> {
    let mut input = BufReader::with_capacity(64 * 1024, reader);
    let mut h = INITIAL;
    let mut block = [0; 64];
    let mut used = 0;
    let mut length = 0u64;
    loop {
        match input.read(&mut block[used..]) {
            Ok(0) => break,
            Ok(n) => {
                used += n;
                length = length
                    .checked_add(8 * n as u64)
                    .ok_or_else(|| io::Error::other("SHA-256 length overflow"))?;
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
        if used == 64 {
            compress(&mut h, &block);
            used = 0;
        }
    }
    block[used] = 0x80;
    block[used + 1..].fill(0);
    if used >= 56 {
        compress(&mut h, &block);
        block.fill(0);
    }
    block[56..].copy_from_slice(&length.to_be_bytes());
    compress(&mut h, &block);
    Ok(h.iter().map(|v| format!("{v:08x}")).collect())
}
pub fn verify_sha256sums(manifest: &str, filename: &str, actual_hex: &str) -> Result<(), String> {
    let mut found = false;
    for line in manifest.lines() {
        let mut parts = line.split_ascii_whitespace();
        let (Some(hash), Some(name)) = (parts.next(), parts.next()) else {
            continue;
        };
        let name = name.strip_prefix('*').unwrap_or(name);
        if name.strip_prefix("./").unwrap_or(name) != filename {
            continue;
        }
        if found || parts.next().is_some() {
            return Err(format!("ambiguous checksum for {filename}"));
        }
        if !crate::install_dir::valid_sha256(hash) || !hash.eq_ignore_ascii_case(actual_hex) {
            return Err(format!("checksum mismatch for {filename}"));
        }
        found = true;
    }
    if found {
        Ok(())
    } else {
        Err(format!("missing checksum for {filename}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn vectors() {
        for (input, expected) in [
            (
                "".to_owned(),
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            ),
            (
                "abc".to_owned(),
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            ),
            (
                "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq".to_owned(),
                "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
            ),
            (
                "a".repeat(1_000_000),
                "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0",
            ),
        ] {
            assert_eq!(digest(input.as_bytes()).unwrap(), expected);
        }
    }
    #[test]
    fn manifest() {
        let h = "ab".repeat(32);
        for prefix in ["", "*", "./", "*./"] {
            assert_eq!(
                verify_sha256sums(&format!("{h}  {prefix}compose.yaml\n"), "compose.yaml", &h),
                Ok(())
            );
        }
        for m in [
            format!("{h}  other"),
            format!("{}  compose.yaml", "c".repeat(64)),
            format!("{h}  compose.yaml\n{h}  compose.yaml"),
        ] {
            assert!(verify_sha256sums(&m, "compose.yaml", &h).is_err());
        }
    }
}
