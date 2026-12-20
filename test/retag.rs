//! Build the library with -Zcodegen-emit-retag. Its caller and runtime
//! must be built separately so the runtime cannot instrument itself.
#[cfg(tagged)]
#[repr(C)]
pub struct Group<'a>(pub &'a u32, pub &'a u32, pub &'a u32);

#[cfg(tagged)]
#[inline(never)]
pub fn visit(input: &u32, group: Group<'_>) -> u32 {
    input
        .wrapping_add(*group.0)
        .wrapping_add(*group.1)
        .wrapping_add(*group.2)
}

#[cfg(not(tagged))]
mod runtime {
    use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

    pub static REGISTER: AtomicUsize = AtomicUsize::new(0);
    pub static MEMORY: AtomicUsize = AtomicUsize::new(0);

    // A shared reference to a frozen u32, protected at function entry.
    fn check(size: usize, flags: u8, im: *const (), pin: *const ()) {
        assert_eq!((size, flags), (4, 9));
        assert!(im.is_null() && pin.is_null());
    }

    #[unsafe(no_mangle)]
    unsafe extern "C" fn __rust_retag_reg(
        ptr: *const u32,
        size: usize,
        flags: u8,
        im: *const (),
        pin: *const (),
    ) -> *const u32 {
        check(size, flags, im, pin);
        REGISTER.fetch_add(unsafe { *ptr } as usize, Relaxed);
        ptr
    }

    #[unsafe(no_mangle)]
    unsafe extern "C" fn __rust_retag_mem(
        slot: *const *const u32,
        size: usize,
        flags: u8,
        im: *const (),
        pin: *const (),
    ) {
        check(size, flags, im, pin);
        MEMORY.fetch_add(unsafe { **slot } as usize, Relaxed);
    }
}

#[cfg(not(tagged))]
fn main() {
    use std::sync::atomic::Ordering::Relaxed;
    assert_eq!(tagged::visit(&1, tagged::Group(&2, &4, &8)), 15);
    assert_eq!(runtime::REGISTER.load(Relaxed), 1);
    assert_eq!(runtime::MEMORY.load(Relaxed), 14);
}
