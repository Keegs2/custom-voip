# Dev-only seed / maintenance scripts

Nothing in this directory runs automatically on `initdb`.

`21_account_cleanup.sql` was removed. It was a destructive demo reset that
depended on the legacy demo customers 1-5 (it failed mid-script on the current
base) and it created demo users with a password stored in the repository. No
script in this repository creates a user with a known password.

To create users on a sandbox database:

- The first administrator is created by the API at startup when the `users`
  table has no admin and `BOOTSTRAP_ADMIN_EMAIL` + `BOOTSTRAP_ADMIN_PASSWORD`
  (at least 12 characters) are set.
- The sandbox tenants and their users are created by
  `scripts/sandbox/create_test_users.py`, which reads the password from stdin:

      docker exec -i voip-api python - < scripts/sandbox/create_test_users.py

  See the header of that script for the accounts it creates and its options.
