# Optional Dolby Atmos delivery through AWS

balag can encode a saved 7.1.4 master into an official Dolby Atmos MP4 using
**AWS Elemental MediaConvert in your own AWS account**, run from a Modal worker.
This is optional: balag's own exports (multichannel masters, 5.1 E-AC-3 MP4,
stereo fold) need no AWS. Charges are billed to your account; a full-length
audio-only encode has cost on the order of a cent, plus small S3 transfer.

## One-time setup

1. **Deploy the stack.** In CloudFormation, create a stack from
   [`infra/aws/atmos-pilot.json`](../infra/aws/atmos-pilot.json) in your chosen
   region. It creates a private, encrypted scratch bucket with one-day object
   expiry, one on-demand MediaConvert queue limited to one concurrent job, the
   MediaConvert service role and a limited IAM user `balag-atmos`. It creates
   no access key, job, server or reserved capacity.
2. **Create one access key** for `balag-atmos` (IAM → Users → Security
   credentials → "Application running outside AWS").
3. **Store it only as a Modal secret** named `balag-atmos-aws` with
   `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, using the Modal dashboard or
   `modal secret create` on your own machine. Do not put it in files, chat,
   command history or Git.
4. **Verify the identity** with one free STS call (no upload or encode):
   `modal run scripts/modal_atmos_identity.py --account ACCOUNT_ID`.
   Both `account_matches` and `principal_is_balag_atmos` must be `True`.
5. **Initialize the spend ledger** that every submission reserves against:
   `.balag-cache/aws-atmos-budget.json` containing
   `{"ceiling_us_cents": 1000, "reservations": {}}`. Each official encode
   reserves a fixed cap before submitting and settles with its job ID; the
   ledger refuses submissions past its ceiling.
6. Consider an **AWS Budgets** alert as a delayed backstop.

The worker refuses any principal other than `balag-atmos` before uploading.

## Rotating the key (about every 90 days)

1. Create a second access key for `balag-atmos`; keep the old one active.
2. Replace both values in the Modal secret `balag-atmos-aws`.
3. Re-run the identity check above.
4. Deactivate the old key, re-run the check, then delete the old key.

## Cleanup

Delete scratch objects after verified local recovery; the one-day expiry is a
fallback. The bucket is retained on stack deletion so an accidental teardown
cannot delete an unrecovered result; empty and delete it explicitly when done.
