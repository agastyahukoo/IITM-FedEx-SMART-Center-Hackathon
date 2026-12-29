# Access

## Single sign-on

Register Tracer with your identity provider as a confidential web client that uses the authorization code flow with PKCE.

| Setting | Value |
| --- | --- |
| Redirect address | `https://YOUR-HOST/api/v1/auth/sso/callback` |
| Scopes | `openid profile` |
| Signing algorithms | RS256, PS256 or ES256 |

Put the client secret in `secrets/oidc_client_secret`. Set `OIDC_ISSUER`, `OIDC_CLIENT_ID` and `IDENTITY_ALLOWLIST` in `production.env`. The allowlist is a file with one anchored pattern per provider host, such as `^login\.example\.com$`. Include the hosts of the token and key addresses. If the provider uses a private certificate authority, name it with `TRACER_OIDC__AUTHORITY`.

Tracer identifies a person by issuer and subject, never by email address. By default only people who are already provisioned can sign in. Local passwords work for the administrator alone. Set `LOCAL_LOGIN=off` once single sign-on has been tested, and keep a tested way back in.

## Provisioning

Point your provider's SCIM 2.0 client to `https://YOUR-HOST/scim/v2` with the token in `secrets/scim_token`. Users can be created, listed, updated and disabled. Groups are not supported, so projects are assigned with the map below. Disabling an account ends its sessions at once. An administrator can also disable a person in the review page.

## Assign projects

Write one complete map of organisations, projects and members. Every project needs an owner.

```json
{
  "accounts": {
    "sasha": {"issuer": "https://login.example.com", "subject": "00u1example"}
  },
  "organizations": [
    {
      "key": "north",
      "name": "North Logistics",
      "projects": [
        {"key": "north-orders", "name": "Orders", "members": {"sasha": "owner"}}
      ]
    }
  ]
}
```

Check it, then apply it.

```bash
docker compose --env-file /srv/tracer/production.env -f compose.production.yaml run --rm operations python -m tracer.db.tenant_access /access/access.json
```

```bash
docker compose --env-file /srv/tracer/production.env -f compose.production.yaml run --rm operations python -m tracer.db.tenant_access /access/access.json --apply
```

| Role | Read reports | Start runs | Decide |
| --- | --- | --- | --- |
| viewer | yes | no | no |
| operator | yes | yes | no |
| reviewer, owner | yes | yes | yes |

The database enforces the map with row-level security, so a mistake in the API cannot show another project's records. A missing project and a forbidden one give the same answer. The map replaces the previous one and each change is recorded.
