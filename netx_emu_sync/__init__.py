'''
Sync EMu multimedia records and NetX assets through the EMu REST and NetX JSON-RPC APIs

- mapping: which EMu column goes to which NetX attribute, and how values convert
- emu_records: an EMu record as the DSS fields the nightly run would give NetX
- emu_to_netx: EMu → NetX attributes, and importing missing files
- netx_to_emu: NetX-owned attributes → EMu
- report: what a run did, record by record
- cli: the command line (run it as sync_emu_netx.py)

See docs/netx_emu_sync/ai_summary_technical.md for the design and its known gaps.
'''
