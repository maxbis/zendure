<?php

declare(strict_types=1);

require_once __DIR__ . '/../login/validate.php';
require_once __DIR__ . '/../common/php/system_config.php';

$systemConfig = loadSystemConfig();
date_default_timezone_set($systemConfig['installation']['timezone']);
$pageConfig = [
    'apiUrl' => 'api/optimizer_scarcity.php',
    'refreshIntervalMs' => 60000,
    'timezone' => $systemConfig['installation']['timezone'],
];
?>
<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <meta name="theme-color" content="#0d0f12">
    <title>Scarcity bands · Zendure</title>
    <link rel="icon" type="image/png" sizes="32x32" href="assets/icons/app-icon-32.png">
    <link rel="stylesheet" href="../themes/graphite-signal-dark/assets/css/theme.css">
    <link rel="stylesheet" href="../themes/graphite-signal-dark/assets/css/components.css">
    <link rel="stylesheet" href="assets/css/app.css">
    <link rel="stylesheet" href="assets/css/optimizer-scarcity.css?v=<?= (int)filemtime(__DIR__ . '/assets/css/optimizer-scarcity.css'); ?>">
    <script>window.OPTIMIZER_SCARCITY_CONFIG = <?= json_encode($pageConfig, JSON_UNESCAPED_SLASHES | JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT); ?>;</script>
    <script src="../themes/graphite-signal-dark/assets/js/graphite-controls.js" defer></script>
    <script src="assets/js/optimizer-scarcity.js?v=<?= (int)filemtime(__DIR__ . '/assets/js/optimizer-scarcity.js'); ?>" defer></script>
</head>
<body data-theme="graphite-signal-dark">
    <div class="gsd-flash-region" data-gsd-flash-region aria-live="polite" aria-relevant="additions"></div>
    <main class="app-shell scarcity-shell" data-component="optimizer-scarcity" data-state="loading" aria-busy="true">
        <header class="app-topbar scarcity-topbar">
            <div class="app-brand">
                <span class="app-brand__mark" aria-hidden="true"><img src="assets/icons/app-icon-180.png" alt=""></span>
                <div class="app-brand__copy">
                    <h1 class="app-brand__title">Scarcity bands</h1>
                    <p class="app-brand__meta" data-role="page-meta">Loading the latest optimizer calculation</p>
                </div>
            </div>
            <div class="app-topbar__actions">
                <a class="gsd-btn gsd-btn--secondary" href="docs.php">Documentation</a>
                <a class="gsd-btn gsd-btn--secondary" href="optimizer.php">Optimizer</a>
                <a class="gsd-btn gsd-btn--secondary" href="./">Live app</a>
                <button class="gsd-icon-btn" type="button" aria-label="Refresh scarcity metrics" data-role="refresh">
                    <svg class="gsd-icon" aria-hidden="true"><use href="../themes/graphite-signal-dark/assets/icons/sprite.svg#refresh"></use></svg>
                </button>
            </div>
        </header>

        <section class="scarcity-loading" data-role="loading" role="status">
            <span class="app-loading-orb" aria-hidden="true"></span>
            <div><strong>Loading scarcity metrics</strong><p>Reading the latest published optimizer calculation…</p></div>
        </section>

        <section class="scarcity-error" data-role="error" role="alert" hidden>
            <svg class="gsd-icon" aria-hidden="true"><use href="../themes/graphite-signal-dark/assets/icons/sprite.svg#error"></use></svg>
            <div><strong>Scarcity metrics unavailable</strong><p data-role="error-message">The API could not be loaded.</p></div>
            <button class="gsd-btn gsd-btn--secondary" type="button" data-role="retry">Try again</button>
        </section>

        <div class="scarcity-content" data-role="content" hidden>
            <section class="scarcity-banner" data-role="status-banner" role="status">
                <svg class="gsd-icon" aria-hidden="true"><use href="../themes/graphite-signal-dark/assets/icons/sprite.svg#info"></use></svg>
                <div><strong data-role="status-title">Checking calculation</strong><p data-role="status-copy">—</p></div>
            </section>

            <section class="scarcity-summary" aria-label="Scarcity calculation summary">
                <article class="gsd-card scarcity-metric"><span>Algorithm</span><strong data-role="algorithm">—</strong><small>Whether active bands influence optimizer decisions.</small></article>
                <article class="gsd-card scarcity-metric"><span>Activation refill</span><strong data-role="activation-percent">—</strong><small>Current forecast refill capability used to activate bands.</small></article>
                <article class="gsd-card scarcity-metric"><span>Applied bands</span><strong data-role="applied-count">—</strong><small>Active bands currently adding virtual discharge cost.</small></article>
                <article class="gsd-card scarcity-metric"><span>Calculation age</span><strong data-role="age">—</strong><small>Age of the published optimizer calculation.</small></article>
            </section>

            <section class="gsd-card scarcity-section" aria-labelledby="activation-title">
                <div class="scarcity-section__header"><div><h2 id="activation-title">Scarcity activation and scheduled refill</h2><p>Forecast refill capability activates the current bands before optimization. Scheduled refill remains a diagnostic outcome.</p></div></div>
                <div class="scarcity-forecast-comparison">
                    <article class="scarcity-forecast-card scarcity-forecast-card--activation">
                        <span class="scarcity-forecast-card__eyebrow">Current activation input</span>
                        <strong class="scarcity-forecast-card__value" data-role="activation-percent-large">—</strong>
                        <p>The single refill value compared with every configured band boundary.</p>
                        <dl class="scarcity-forecast-card__facts">
                            <div><dt>Source</dt><dd data-role="activation-source">—</dd></div>
                            <div><dt>Calculation</dt><dd data-role="activation-source-time">—</dd></div>
                            <div class="scarcity-forecast-card__wide"><dt>Forecast horizon</dt><dd><span data-role="activation-horizon-start">—</span> → <span data-role="activation-horizon-end">—</span></dd></div>
                            <div class="scarcity-forecast-card__wide"><dt>Availability</dt><dd data-role="activation-reason">—</dd></div>
                        </dl>
                        <small>This value is calculated from the current SoC, forecast solar surplus, and grid charging that can serve a profitable later use or export opportunity.</small>
                    </article>
                    <article class="scarcity-forecast-card scarcity-forecast-card--scheduled">
                        <span class="scarcity-forecast-card__eyebrow">Current schedule · diagnostic outcome</span>
                        <strong class="scarcity-forecast-card__value" data-role="scheduled-refill-percent">—</strong>
                        <p>Scheduled SoC gain as a share of this run's starting gap to maximum.</p>
                        <dl class="scarcity-forecast-card__facts">
                            <div><dt>Starting SoC</dt><dd data-role="scheduled-starting-soc">—</dd></div>
                            <div><dt>Maximum allowed</dt><dd data-role="maximum-soc">—</dd></div>
                            <div><dt>Maximum scheduled</dt><dd data-role="maximum-scheduled-soc">—</dd></div>
                            <div><dt>Scheduled gain</dt><dd data-role="scheduled-gain">—</dd></div>
                            <div><dt>Ending SoC</dt><dd data-role="ending-soc">—</dd></div>
                            <div><dt>Outcome time</dt><dd data-role="outcome-time">—</dd></div>
                        </dl>
                        <small>This value describes the selected plan and does not feed the next scarcity calculation.</small>
                    </article>
                    <aside class="scarcity-forecast-explanation">
                        <strong>Why can these values differ?</strong>
                        <p>Activation measures available refill capacity before optimization. Scheduled refill reports how much of that opportunity the optimizer actually selects.</p>
                    </aside>
                </div>
                <div class="scarcity-refill-bar" aria-hidden="true"><span data-role="activation-bar"></span></div>
            </section>

            <section class="gsd-card scarcity-section" aria-labelledby="gross-refill-title">
                <div class="scarcity-section__header"><div><h2 id="gross-refill-title">Forecast refill capability</h2><p>Solar surplus and profit-qualified grid capacity determine the refill percentage used to activate scarcity bands.</p></div></div>
                <div class="scarcity-forecast-comparison scarcity-forecast-comparison--single">
                    <article class="scarcity-forecast-card scarcity-forecast-card--gross">
                        <span class="scarcity-forecast-card__eyebrow">Available refill opportunity</span>
                        <strong class="scarcity-forecast-card__value" data-role="gross-refill-percent">—</strong>
                        <p>Share of the current gap that could be restored if every qualifying opportunity charged without intervening battery use.</p>
                        <dl class="scarcity-forecast-card__facts">
                            <div><dt>Starting SoC</dt><dd data-role="starting-soc">—</dd></div>
                            <div><dt>Maximum SoC</dt><dd data-role="gross-maximum-soc">—</dd></div>
                            <div><dt>Current gap</dt><dd data-role="current-gap">—</dd></div>
                            <div><dt>Gross refill</dt><dd data-role="gross-refill-points">—</dd></div>
                            <div class="scarcity-forecast-card__wide"><dt>Gross-only SoC ceiling</dt><dd data-role="gross-refill-ceiling">—</dd></div>
                        </dl>
                        <small>This upper-bound capability is the one-way activation input; optimizer decisions do not feed back into it.</small>
                    </article>
                </div>
                <dl class="scarcity-details">
                    <div><dt>Current energy gap</dt><dd data-role="required-refill">—</dd><small>Energy needed at calculation time to reach the configured maximum SoC.</small></div>
                    <div><dt>Solar refill</dt><dd data-role="solar-refill">—</dd><small>Usable forecast solar surplus after charging limits and efficiency.</small></div>
                    <div><dt>Profit-qualified grid refill</dt><dd data-role="grid-refill">—</dd><small>Charging capacity matched to later profitable household use or export capacity.</small></div>
                    <div><dt>Qualifying charge slots</dt><dd data-role="qualified-charge-slots">—</dd><small>Forecast slots with at least one profitable later value match.</small></div>
                    <div><dt>Qualifying value slots</dt><dd data-role="qualified-value-slots">—</dd><small>Later slots offering profitable household savings or export value.</small></div>
                    <div><dt>Profit hurdle</dt><dd data-role="profit-hurdle">—</dd><small>Configured minimum margin per grid-charged kWh, before battery wear.</small></div>
                    <div><dt>Round-trip efficiency</dt><dd data-role="refill-efficiency">—</dd><small>Energy retained across the matched charge and discharge pair.</small></div>
                    <div><dt>Gross available refill</dt><dd data-role="total-refill">—</dd><small>Solar and profit-qualified grid opportunities combined, before subtracting scheduled battery use.</small></div>
                    <div><dt>Coverage of current gap</dt><dd data-role="refill-factor">—</dd><small>Gross available refill divided by the current energy gap.</small></div>
                    <div><dt>Forecast horizon</dt><dd data-role="horizon">—</dd><small>The period searched for solar and profit-qualified grid charging opportunities.</small></div>
                </dl>
            </section>

            <section class="gsd-card scarcity-section" aria-labelledby="prices-title">
                <div class="scarcity-section__header"><div><h2 id="prices-title">Price references</h2><p>The horizon average and historical band percentiles value stored energy. Refill qualification uses chronological forecast price spreads instead.</p></div></div>
                <div class="scarcity-reference-groups">
                    <section class="scarcity-reference-group" aria-labelledby="horizon-reference-title">
                        <h3 id="horizon-reference-title">Forecast-horizon reference</h3>
                        <dl class="scarcity-details scarcity-details--horizon">
                            <div><dt>Horizon-average terminal value</dt><dd data-role="terminal-price">—</dd><small>Average consumer price across the current optimizer horizon.</small></div>
                        </dl>
                    </section>
                    <section class="scarcity-reference-group" aria-labelledby="historical-reference-title">
                        <h3 id="historical-reference-title">Historical references</h3>
                        <dl class="scarcity-details scarcity-details--prices">
                            <div><dt>History source</dt><dd data-role="history-source">—</dd><small>Price database first, with local JSON files as fallback.</small></div>
                            <div><dt>History period</dt><dd data-role="history-period">—</dd><small>Completed local dates included in the percentile calculation.</small></div>
                            <div><dt>Hourly samples</dt><dd data-role="sample-count">—</dd><small>At least 168 valid hourly prices are required.</small></div>
                            <div><dt>Weighting half-life</dt><dd data-role="half-life">—</dd><small>Prices this old receive half the weight of the newest prices.</small></div>
                        </dl>
                    </section>
                </div>
                <div class="scarcity-percentile" data-role="percentile-panel" hidden>
                    <div class="scarcity-percentile__header">
                        <div><h3>Weighted price percentiles</h3><p>Historical consumer price at each percentile, with the optimizer’s current references highlighted.</p></div>
                    </div>
                    <div class="scarcity-percentile__chart" data-role="percentile-chart"></div>
                    <div class="scarcity-percentile__legend" data-role="percentile-legend" aria-label="Price percentile references"></div>
                </div>
                <div class="scarcity-distribution" data-role="distribution-panel" hidden>
                    <div class="scarcity-distribution__header">
                        <div><h3>Historical price distribution</h3><p>How often completed historical hourly consumer prices occurred. Weighted share matches the recency weighting used by scarcity.</p></div>
                        <div class="scarcity-distribution__modes" role="group" aria-label="Price distribution scale">
                            <button type="button" data-distribution-mode="weighted" aria-pressed="true">Weighted share</button>
                            <button type="button" data-distribution-mode="hours" aria-pressed="false">Actual hours</button>
                        </div>
                    </div>
                    <div class="scarcity-distribution__chart" data-role="distribution-chart"></div>
                    <p class="scarcity-distribution__note" data-role="distribution-note">—</p>
                </div>
            </section>

            <section class="scarcity-section scarcity-bands-section" aria-labelledby="bands-title">
                <div class="scarcity-section__header"><div><h2 id="bands-title">Scarcity bands</h2><p>Deeper energy requires a more exceptional price when forecast refill is limited. Values are virtual optimizer costs, not bill charges.</p></div></div>
                <div class="scarcity-bands" data-role="bands"></div>
            </section>

            <section class="gsd-card scarcity-section scarcity-explainer" aria-labelledby="logic-title">
                <div class="scarcity-section__header"><div><h2 id="logic-title">How to read this page</h2><p>The optimizer applies the calculation in three steps.</p></div><a class="gsd-btn gsd-btn--secondary" href="docs.php?doc=planner%2Fscarcity-bands.md">Read full documentation</a></div>
                <ol><li>Calculate refill capability from current SoC, forecast solar surplus, and grid charging matched to later profitable value.</li><li>Activate each band whose boundary is at least as high as that capability percentage.</li><li>Optimize once with those fixed bands, then publish scheduled refill as a diagnostic outcome.</li></ol>
            </section>
        </div>
    </main>
</body>
</html>
