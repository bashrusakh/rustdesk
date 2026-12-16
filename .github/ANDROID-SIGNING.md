# Android release signing

Create and securely back up a dedicated Android release keystore before enabling
production builds. Keep it unchanged for all future APK updates for the same
application ID. Do not reuse the debug key, commit the keystore, or send its
passwords in a DeskForge build payload.

Set these GitHub Actions repository secrets in the client fork:

- `ANDROID_SIGNING_KEYSTORE_B64`: base64 of the keystore bytes, without line breaks
- `ANDROID_SIGNING_STORE_PASSWORD`: keystore password
- `ANDROID_SIGNING_KEY_ALIAS`: private key alias
- `ANDROID_SIGNING_KEY_PASSWORD`: private key password

The Android workflow requires all four secrets, signs the release APK with the
configured key in a separate post-build step (the intermediate debug-signed APK
is never published), verifies the final APK's signer against the keystore
certificate, and removes temporary signing files. Credentials are not passed
to Flutter/Gradle or written into the source tree. The signing step shares the
build runner; this does not establish a separate runner trust boundary. Missing or invalid signing material fails the
build rather than falling back to a debug signature.

A new signing key cannot update an app signed with a different key. Preserve the
key independently of CI and the repository. This configuration uses one signing
identity per client fork; different application IDs can share that identity.

DeskForge still requires its separate `WORKFLOW_PAYLOAD_KEY` and an approved
signed workflow tag. Do not move an existing signed tag; publish a new signed
tag after validating the workflow.
