# GAP-C source verification

This review covers additional market-state fields for the BTC research window
beginning April 2023. Admission requires an exact field definition, a stable
public endpoint that works without credentials or a browser, coverage of the
requested history, and permission to retain the response for the intended
research use. Until all four are established, the field stays `UNAVAILABLE`.

| Field | Candidate checked | Disposition |
| --- | --- | --- |
| Gold | Stooq CSV and [LBMA benchmark documentation](https://www.lbma.org.uk/prices-and-data/precious-metal-prices) | `UNAVAILABLE`. Owner reported that Stooq returned a JavaScript challenge. An exact April 2023 benchmark feed with confirmed unattended access and retention terms was not established. |
| BTC dominance | [CoinGecko historical global chart documentation](https://docs.coingecko.com/reference/global-market-cap-chart) | `UNAVAILABLE`. A documented keyless series with an exact dominance numerator and denominator, coverage from April 2023 and verified retention terms was not established. BTC price or volume cannot substitute for dominance. |
| BTC realized price | [Coin Metrics API documentation](https://docs.coinmetrics.io/api/v4/) and [Glassnode API documentation](https://docs.glassnode.com/basic-api/api) | `UNAVAILABLE`. Owner found that Coin Metrics Community denied daily `CapRealUSD`. No alternate keyless, retention-cleared realized-price history was verified. Spot price cannot substitute for realized price. |
| Gold/silver ratio | Stooq and [World Bank Pink Sheet](https://www.worldbank.org/en/research/commodity-markets) | `UNAVAILABLE`. No exact historical ratio feed with confirmed keyless script access and retention terms was verified. A quotient of separately averaged monthly gold and silver series would measure something different. |
| News flag | [GDELT DOC API](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/) | `UNAVAILABLE`. Owner reported a working endpoint limited to one request per five seconds. That observation establishes neither full April 2023 coverage nor permitted retention of responses for the exact news-flag definition. A missing response cannot be treated as a negative flag. |

The documentation requests from the development environment received HTTP
403. Those access results did not establish provider terms or prove that the
same URLs would fail elsewhere. No live market-data capture was run. The
existing FRED work and its allowlist are outside this review.

If a source is later verified, its separate opt-in capture command must durably
resume bounded chunks on E:, checksum retained bytes, honor the documented
rate limit, and record availability no earlier than completed ingest. A new
download cannot retroactively make a point available to an April 2023 decision.
