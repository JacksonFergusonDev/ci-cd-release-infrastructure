//! Prints its version, so build-rust-binary's version check has something to read.

fn main() {
    if std::env::args().any(|arg| arg == "--version" || arg == "-V") {
        println!("selftest-hello {}", env!("CARGO_PKG_VERSION"));
    } else {
        println!("Hello from the release self-test.");
    }
}
