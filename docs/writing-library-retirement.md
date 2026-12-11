# Private writing library retirement

New website memberships are closed by default. `WRITING_MEMBERSHIP_SIGNUPS=open` re-enables them only while the library is published.

`WRITING_LIBRARY_PUBLICATION=unpublished` retires reader pages with HTTP 410. It also removes K. W. Snyder Writing categories from site search and public blog sitemaps and removes the membership entry from page sitemaps. Signed-in members lose reader access if this setting is enabled. The author can still edit originals in the admin dashboard. Membership billing help and account access remain reachable, and the publication switch does not write to PayPal or the database.

Before activation, reconcile the affected membership plans in PayPal with the site's subscriber records, including pending approvals, upcoming charges, and paid-through periods. Obtain approval for any provider action. The website signup switch does not expire a checkout already opened at PayPal or stop renewals. Keep storefront checkout and subscription accounting intact.

Set `WRITING_LIBRARY_PUBLICATION=published` to restore reader routes without restoring new signups. Verify the two domains, Journal, Bookstore, Writing Services, and the email signup after release. Separately check any intentionally copied material or separately hosted media and old search caches before making claims about what is gone from the wider web.
