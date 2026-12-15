# RDTP status

**M0 complete.** Production client implementation starts in M1.

- Verified on Ubuntu 24.04.3 LTS, WSL 2.7.14.0, kernel `6.18.33.2-microsoft-standard-WSL2`, OpenJDK 11.0.33.1, and Maven 3.9.9. The original apt installation required interactive sudo. The documented project-local Maven installation also supports the build.
- The Git submodule at `upstream` pins `282acbb04d6b508733c58f2bac0209edf3f92e2d`. Build and run procedures are in [README.md](README.md). The Java source is unchanged.
- Both UDP ports listed all four fixtures, returned 206960 bytes as the size of `test1`, and returned the expected bytes for a one-byte read, a three-datagram range, and an EOF-clamped range. Both rejected offset zero. Isolated shaping delayed each selected path by about 120 ms while the other stayed below 2 ms in the original M0 runs. A separate namespace test verified a 1 Mbit/s TBF cap.
- The wire format uses a 10-byte big-endian `!BBII` header and one-based inclusive offsets. The shipped data payload buffer is 720 bytes. Use both offsets to trim the final chunk, and resolve file IDs per endpoint.

## Handoff

Run `git rev-parse HEAD` to identify the foundation checkout and record that hash with subsequent handoffs. Follow [PROJECT_PLAN.md](PROJECT_PLAN.md) for ownership and review [INTERFACES.md](INTERFACES.md) before M1. The smoke harness covers local WSL networking. Cross-host UDP remains untested.
