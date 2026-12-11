# Server Installation Troubleshooting

These tips apply to the application's automatic installation of the Mumble server
and MediaMTX (the server used for WebRTC output), not to building the application.
Both installers use the same GitHub download code.

## Windows: `SSL: CERTIFICATE_VERIFY_FAILED`

If automatic server installation fails with `CERTIFICATE_VERIFY_FAILED` while
fetching release information or downloading the installer from GitHub, this is
an HTTPS download issue, not a Mumble or WebRTC connection error.

On one Windows PC, running the following command in PowerShell and then retrying
the Mumble installation resolved the issue:

```powershell
Invoke-WebRequest https://api.github.com -UseBasicParsing
```

After the request succeeds, restart the application and retry the installation.
PowerShell uses Windows certificate validation, which can automatically retrieve
missing root or intermediate certificates. This may refresh the local certificate
store or cache and allow Python's HTTPS requests to succeed afterward. The exact
cause in the reported case was not confirmed; `-UseBasicParsing` does not disable
certificate verification.

This is an occasional Windows environment issue, not necessarily a damaged
certificate store. If the command fails or the installation still reports the
error, check the system date and time, install pending Windows updates, and check
whether a corporate proxy or antivirus HTTPS inspection requires a trusted
certificate supplied by your administrator. Keep the complete error message for
further diagnosis.

**Do not disable TLS certificate verification or install untrusted certificates
as a workaround**, especially when downloading executable server binaries.
