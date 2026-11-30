# ATLAS #348 — handoff for one verified close on Windows

[30 November, 10:30 UTC slot supplement](SLOT-20261130-AR.md)

[ابدأ هنا يا عزيز — دليل ويندوز المختصر](START-HERE-AR.md)

**Release verified.** GitHub reports #348 merged into main from reviewed head `400152b365f22a36306f02f2d7e0023a12d1d27e` at `c052f3b5a6371343dbcf3043dc9dfc8ed4210657`. Candidate service SHA-256 is `ec216c43377d4cef30aaa4f2d53af2a5b0fa31150a932720967a0a1d6dd726c1`. The guide branch is for these companion files only. The runtime worktree comes from the merged release. Keep all four scripts together. Aziz or his designated Windows operator performs the steps.

| Proposed slot, pending owner selection | Collection starts before | First witness expected from | Arm once at | Target close and cutoff | Policy expires |
| --- | --- | --- | --- | --- | --- |
| Dec 1, 2026 | 00:00 UTC / 03:00 Riyadh | 00:01 UTC / 03:01 Riyadh | 03:44 UTC / 06:44 Riyadh | 03:45 UTC / 06:45 Riyadh; attempt +25s | 03:46 UTC / 06:46 Riyadh |
| Dec 2, 2026 fallback | 00:00 UTC / 03:00 Riyadh | 00:01 UTC / 03:01 Riyadh | 03:44 UTC / 06:44 Riyadh | 03:45 UTC / 06:45 Riyadh; attempt +25s | 03:46 UTC / 06:46 Riyadh |

Choose the fallback only after approval for that date and generate fresh policy bytes and an independent hash. Dec 1 config SHA-256: `2d2fde48a146834bb6187c87e680b8e6158bf60a8b99a83521b2aea8ebbd1913`. Dec 2 config SHA-256: `233fffb423f7bb9fd1db2d5aed4d87934ae7ab88ff5e5e176d3a708d18ee7f0b`. The policy file hash depends on actual approved private references and local paths.

1. **Prepare before midnight UTC.** In PowerShell, change to the folder containing the guide files. Set the actual SHA and approved date. Expect `PINNED_DEPENDENCY_BYTES_VERIFIED` followed by `FIRST_CLOSE_PREPARED`. Pause if the script reports a failure or asks for an account credential.
2. **Start capture in the same window before midnight UTC.** Leave it open, with Windows awake on AC power and a stable network through the readback. The command creates a new database under the selected pilot root. The mode disables REST recovery and keeps gaps open.
3. **Open a second PowerShell window in the guide directory.** Run the read-only check with the selected root/date. Before midnight expect `SERVICE_START` with `rest_recovery=disabled` and `CONNECTED` for that run. From 00:01 UTC expect first witness for 00:00 UTC. Recheck before arming. Stop with a missing witness, gap, mismatched producer, wrong slot or unresolved disconnect. The diagnostic reports the latest run only. The verified wrapper enforces the complete 225-minute window and receipt checks at the cutoff.

~~~powershell
$sha = 'c052f3b5a6371343dbcf3043dc9dfc8ed4210657'
$date = '2026-12-01'
$root = 'E:\ATLAS\ForwardFirstClose-' + $date.Replace('-', '')
& .\prepare_first_close.ps1 -ReleaseSha $sha -Date $date
# In the prepared window, before 00:00 UTC, after source authorization:
& .\invoke_first_close.ps1 -Mode Capture -ReleaseSha $sha -Date $date
~~~

~~~powershell
# In the second PowerShell window, in the guide folder:
$sha = 'c052f3b5a6371343dbcf3043dc9dfc8ed4210657'
$date = '2026-12-01'
$root = 'E:\ATLAS\ForwardFirstClose-' + $date.Replace('-', '')
py -3.12 -B .\read_first_close_source.py $root $date
~~~

4. **Generate the one-shot policy after the approved custody reference is available.** Enter actual source-rights and custody references when prompted. Verify the displayed config SHA against the table values. Compute the exact UTF-8 file hash independently and record the approved hash via a separate channel. Keep the file and private references on the host. The printed local hash alone does not represent approval.

~~~powershell
py -3.12 -B .\first_close_policy.py $root $date
if ($LASTEXITCODE -ne 0) { throw 'FIRST_CLOSE_POLICY_BUILD_FAILED' }
certutil.exe -hashfile (Join-Path $root 'first-close-policy.json') SHA256
~~~

5. **Arm one research attempt** once the source is healthy and policy pin is approved. Run at 03:44 UTC / 06:44 Riyadh. Enter the independently pinned hash. The current last minute is verified by the release wrapper at the cutoff.

~~~powershell
$approvedPin = (Read-Host 'Approved independent SHA-256').Trim().ToLowerInvariant()
& .\invoke_first_close.ps1 -Mode Research -ReleaseSha $sha -Date $date -PolicySha256 $approvedPin
~~~

Success: send the original `FORWARD_FIRST_CLOSE_VERIFIED` JSON with the release SHA and policy SHA. The JSON must show the selected slot, `WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW`, zero orders and trading authority NONE. On a block send the first error code. If collection started late or if the close was missed, send the chosen date and `FIRST_CLOSE_SLOT_MISSED`. Do not replay it on a later close. At completion or cancellation, the owner stops the one-slot collector with Ctrl+C. This handoff grants no continuous research or paper activation.
