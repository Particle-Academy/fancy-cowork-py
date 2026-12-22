<?php

declare(strict_types=1);

/*
 * Writes tests/fixtures/php-reference.json: what the PHP engine answers, so the
 * Python suite can compare itself with it without PHP installed.
 *
 *     php scripts/generate_fixtures.php <fancy-cowork-php checkout, with vendor/>
 *
 * Seeded, so the same PHP version of the package writes the same file. Run it on a
 * released commit. It covers the engine, not the handlers. Left to this repo's own
 * tests: a second identity on anything but `join` and `intent`, what sits beside an app
 * payload, and empty objects, which PHP cannot tell from empty lists.
 */

use FancyCowork\Engine\Config;
use FancyCowork\Engine\Engine;
use FancyCowork\Engine\EngineHost;
use FancyCowork\Engine\Glob;
use FancyCowork\Engine\SessionState;
use FancyCowork\Engine\Wire;

$checkout = $argv[1] ?? null;
if ($checkout === null || ! is_file("$checkout/vendor/autoload.php")) {
    fwrite(STDERR, "usage: php scripts/generate_fixtures.php <fancy-cowork-php checkout, with vendor/>\n");
    exit(2);
}
require "$checkout/vendor/autoload.php";

mt_srand(20261222);

function pick(array $from): mixed
{
    return $from[mt_rand(0, count($from) - 1)];
}
function chance(int $percent): bool
{
    return mt_rand(1, 100) <= $percent;
}

const REFS = ['a', 'b', 'c', 'user:4', "\u{e9}va"];
const HANDLES = ['name', 'card.number', 'card.cvc', 'save', 'form.pay'];
const ROUTES = ['/', '/next', '/next?tab=2#top', '/admin/users', '/admin/users/7/edit', "/caf\u{e9}"];

function config(): array
{
    $config = ['consent' => pick(['none', 'notify', 'accept'])];
    $mode = pick(['free', 'ranked', 'ranked', 'baton', 'baton']);
    $config['control'] = ['mode' => $mode];
    if ($mode === 'ranked') {
        $config['control'] += ['rank' => ['a' => 10, 'b' => 5, 'c' => 5.5], 'scope' => pick(['view', 'session'])];
        if (chance(50)) {
            $config['control']['idleMs'] = pick([200, 1000]);
        }
    }
    if (chance(20)) {
        $config['subject'] = pick(['b', 'c']);
    }
    if (chance(50)) {
        $config['limits'] = array_filter([
            'mask' => chance(50) ? ['card.*'] : [],
            'viewOnly' => chance(40) ? ['*pay', 'save'] : [],
            'deny' => chance(50) ? [pick([
                ['routes' => ['/admin/*']],
                ['kinds' => ['submit'], 'handles' => ['form.*']],
                ['kinds' => ['visit'], 'routes' => ['/admin*edit']],
                ['when' => 'never'],
                ['kinds' => ['scroll'], 'when' => 'always'],
                ['kinds' => ['focus'], 'when' => 'undefined'],
            ])] : [],
            'allow' => chance(30) ? [pick([
                ['kinds' => ['visit', 'scroll', 'field', 'focus']],
                ['handles' => ['name', 'card.*']],
                ['routes' => ['/', '/next'], 'when' => 'always'],
            ])] : [],
        ]);
        // PHP cannot tell an empty map from an empty list, and Python refuses a list.
        if ($config['limits'] === []) {
            unset($config['limits']);
        }
    }
    if (chance(40)) {
        $config['rate'] = ['intentsPerSecond' => pick([2, 4]), 'visitsPerSecond' => pick([1, 3]), 'appPerMinute' => pick([1, 3]), 'cursorsPerSecond' => 2];
    }
    if (chance(30)) {
        $config['size'] = ['intentBytes' => 60, 'appBytes' => 20];
    }
    if (chance(20)) {
        $config['maxParticipants'] = 3;
    }

    return $config;
}

function intent(): array
{
    return match (pick(['visit', 'visit', 'scroll', 'field', 'focus', 'click', 'submit', 'control', 'control', 'control', 'app', 'cursor', 'activity', 'bad'])) {
        'visit' => ['kind' => 'visit', 'url' => pick([...ROUTES, '//host.example', '/a b', 'https://host.example/'])],
        'scroll' => ['kind' => 'scroll', 'y' => pick([0, 10, 12.5])] + (chance(30) ? ['anchor' => pick(HANDLES)] : []),
        'field' => ['kind' => 'field', 'handle' => pick(HANDLES), 'value' => pick([1, null, true, "x\u{2028}y", str_repeat('z', 40), ['p' => [1, 2.5]]])],
        'focus' => ['kind' => 'focus', 'handle' => pick(HANDLES)],
        'click' => ['kind' => 'click', 'handle' => pick(HANDLES)],
        'submit' => ['kind' => 'submit', 'handle' => pick(HANDLES)],
        'control' => ['kind' => 'control', 'op' => $op = pick(['request', 'grant', 'grant', 'release', 'revoke'])] + ($op === 'grant' ? ['target' => pick(REFS)] : []),
        'app' => ['kind' => 'app', 'topic' => pick(['note', 'chat:1', 'Bad!']), 'payload' => pick([1, 'hello', str_repeat('p', 30), [1, 2]])],
        'cursor' => pick([['kind' => 'cursor', 'route' => '/', 'x' => 1, 'y' => 2.5], ['kind' => 'cursor', 'route' => '/', 'anchor' => 'name', 'fx' => 0.5, 'fy' => 1.5]]),
        'activity' => ['kind' => 'activity', 'handle' => 'name', 'active' => chance(50)],
        'bad' => ['kind' => 'teleport'],
    };
}

$scenarios = [];
for ($n = 0; $n < 80; $n++) {
    $abilities = [];
    foreach (REFS as $ref) {
        $abilities[$ref] = chance(75) ? ['*'] : pick([['join', 'intent:*', 'view:*'], ['join', 'end', 'follow', 'intent:scroll', 'view:*', 'drive'], ['view:*']]);
    }
    $acting = ['a' => null, 'b' => null, 'c' => 'team-9', 'user:4' => 'u-42', "\u{e9}va" => null];
    $state = pick(['live', 'live', 'live', 'live', 'requested']);
    $case = [
        'name' => "scenario $n",
        'host' => ['identify' => true, 'config' => true, 'members' => chance(80) ? REFS : ['a', 'b', 'c'], 'authorize' => $abilities, 'predicates' => ['always' => true, 'never' => false]],
        'config' => config(),
        'session' => ['state' => $state, 'starter' => 'a', 'participants' => array_map(
            static fn (string $ref): array => ['ref' => $ref, 'route' => pick(ROUTES)] + ($acting[$ref] === null ? [] : ['actingFor' => $acting[$ref]]),
            $state === 'live' ? ['a', 'b', 'c'] : ['a'],
        )],
        'steps' => [],
    ];
    $predicates = $case['host']['predicates'];
    $host = new EngineHost(
        true,
        Config::resolve($case['config']),
        static fn (string $ref): bool => in_array($ref, $case['host']['members'], true),
        static fn (string $ref, string $ability): bool => Glob::any($abilities[$ref] ?? [], $ability),
        static fn (string $name): ?bool => $predicates[$name] ?? null,
    );
    $session = SessionState::create('s1', $state, 'a', $case['session']['participants']);
    $now = 0;
    for ($i = 0; $i < 30; $i++) {
        $now += pick([5, 50, 150, 400, 1100, 3000]);
        $from = pick(['a', 'a', 'b', 'b', 'c', 'c', 'user:4', "\u{e9}va"]);
        $here = isset($session['participants'][$from]);
        $op = pick([...array_fill(0, 24, 'intent'), 'join', 'join', 'join', 'consent', 'follow', 'follow', 'activate', 'activate', 'leave', chance(20) ? 'end' : 'join']);
        if ($session['state'] === 'requested' && chance(50)) {
            $op = 'activate';
        }
        $step = ['op' => $op, 'at' => $now, 'from' => $from];
        $as = $acting[$from];
        if ($here && in_array($op, ['intent', 'join'], true) && chance(5)) {
            $as = 'someone-else';
        }
        if ($as !== null) {
            $step['actingFor'] = $as;
        }
        if ($op === 'intent') {
            $step['intent'] = intent();
            $view = chance(55) ? $from : pick(REFS);
            $known = $session['participants'][$view]['revision'] ?? 0;
            $step['envelope'] = ['id' => "i$i"];
            if (! in_array($step['intent']['kind'], ['app', 'cursor', 'activity'], true)) {
                $step['envelope'] += ['view' => $view, 'revision' => chance(90) ? $known : max(0, $known - 1)];
            } elseif (chance(20)) {
                $step['envelope']['to'] = [pick(REFS)];
            }
        } elseif ($op === 'follow') {
            $step['target'] = pick([...REFS, null, 5]);
        } elseif (in_array($op, ['join', 'activate'], true) && chance(50)) {
            $step['route'] = pick([...ROUTES, '//host.example', 'nowhere', 7]);
        }
        $input = array_diff_key($step, ['op' => 1, 'at' => 1]) + ['now' => $now, 'envelope' => []];
        $result = match ($op) {
            'intent' => Engine::evaluateIntent($host, $session, $input),
            'join' => Engine::evaluateJoin($host, $session, $input),
            'activate' => Engine::evaluateActivate($host, $session, $input),
            'consent' => Engine::evaluateConsent($host, $session, $input),
            'end' => Engine::evaluateEnd($host, $session, $input),
            'leave' => Engine::evaluateLeave($host, $session, $input),
            'follow' => Engine::evaluateFollow($host, $session, $input),
        };
        $session = $result->state;
        $case['steps'][] = $step + ['expect' => $result->decision, 'events' => $result->events];
    }
    $case['state'] = $session;
    $scenarios[] = $case;
}

$urls = ['/', '/a', '//a', 'a', '', '/a//b', '/a\\b', '/a b', "/a\tb", "/a\u{a0}b", "/a\u{2003}b", "/a\u{85}b", "/a\u{180e}b", "/a\u{200b}b", "/a\u{feff}b", "/a\x7f", '/a?b=//c', '/javascript:x', "/caf\u{e9}", 'https://host.example/'];
$globs = [];
foreach (['*', 'a*', '*a', 'a*a', '*a*', 'a.b', 'a**b', '', 'card.*', '[a-z]*', '*b*b'] as $glob) {
    foreach (['', 'a', 'aa', 'aba', 'a.b', 'axb', 'card.number', 'card', "a\nb", 'b', 'bb', '[a-z]x'] as $value) {
        $globs[] = [$glob, $value, Glob::matches($glob, $value)];
    }
}
$envelopes = [[], ['view' => 'a', 'revision' => 0], ['view' => 'a', 'revision' => 2.0], ['view' => 'a', 'revision' => 1.5], ['view' => 'a', 'revision' => -1], ['view' => 'a', 'revision' => '1'], ['view' => 'a', 'revision' => true], ['view' => 'a'], ['view' => '', 'revision' => 0], ['view' => 'constructor', 'revision' => 0], ['view' => 'a', 'revision' => 0, 'to' => ['b', 'c']], ['view' => 'a', 'revision' => 0, 'to' => ['']], ['view' => 'a', 'revision' => 0, 'to' => 'b'], ['view' => 'a', 'revision' => 0, 'to' => array_fill(0, 64, 'b')], ['view' => 'a', 'revision' => 0, 'to' => array_fill(0, 65, 'b')]];
$intents = [['kind' => 'visit', 'url' => str_repeat('x', 2048)], ['kind' => 'visit', 'url' => str_repeat('x', 2049)], ['kind' => 'visit', 'url' => 5], ['kind' => 'scroll', 'y' => true], ['kind' => 'scroll', 'y' => '1'], ['kind' => 'scroll', 'y' => 1, 'anchor' => null], ['kind' => 'scroll', 'y' => 1, 'anchor' => "a\u{1}"], ['kind' => 'field', 'handle' => 'h'], ['kind' => 'field', 'handle' => 'h', 'value' => null], ['kind' => 'click', 'handle' => str_repeat('h', 256)], ['kind' => 'click', 'handle' => str_repeat('h', 257)], ['kind' => 'click', 'handle' => "a\n"], ['kind' => 'click', 'handle' => 3], ['kind' => 'control', 'op' => 'grant'], ['kind' => 'control', 'op' => 'grant', 'target' => 'b'], ['kind' => 'control', 'op' => 'revoke', 'target' => ''], ['kind' => 'control', 'op' => 'steal'], ['kind' => 'app', 'topic' => str_repeat('t', 64), 'payload' => null], ['kind' => 'app', 'topic' => str_repeat('t', 65), 'payload' => null], ['kind' => 'app', 'topic' => "note\n", 'payload' => 1], ['kind' => 'app', 'topic' => 'note'], ['kind' => 'cursor', 'route' => 'x', 'x' => 1, 'y' => 1], ['kind' => 'cursor', 'route' => '/', 'x' => -1, 'y' => 1], ['kind' => 'cursor', 'route' => '/', 'x' => 1], ['kind' => 'cursor', 'route' => '/', 'anchor' => 'a', 'fx' => 0, 'fy' => 1], ['kind' => 'cursor', 'route' => '/', 'anchor' => 'a', 'fx' => 0, 'fy' => 1.01], ['kind' => 'activity', 'handle' => 'h', 'active' => 1], ['kind' => 'activity', 'handle' => 'h', 'active' => false], ['kind' => 1], ['kind' => ['visit']], [1], 'visit', null];
$valid = [];
foreach ($intents as $intent) {
    foreach ([[], ['view' => 'a', 'revision' => 0]] as $envelope) {
        $valid[] = [$intent, $envelope, Wire::validIntent($intent, $envelope)];
    }
}
foreach ($envelopes as $envelope) {
    foreach ([['kind' => 'focus', 'handle' => 'h'], ['kind' => 'control', 'op' => 'request']] as $intent) {
        // Python also checks a control intent's revision; PHP relays whatever it is.
        if ($intent['kind'] === 'control' && ! in_array($envelope['revision'] ?? 0, [0, 2.0], true)) {
            continue;
        }
        $valid[] = [$intent, $envelope, Wire::validIntent($intent, $envelope)];
    }
}

$commit = trim((string) shell_exec('git -C '.escapeshellarg($checkout).' rev-parse HEAD'));
$json = json_encode([
    'source' => 'particle-academy/fancy-cowork',
    'commit' => $commit,
    'scenarios' => $scenarios,
    'sameOrigin' => array_map(static fn (string $url): array => [$url, Wire::isSameOriginPath($url)], $urls),
    'globs' => $globs,
    'jsonBytes' => array_map(static fn (mixed $value): array => [$value, Wire::jsonBytes($value)], [null, true, false, 0, -5, 1.5, 0.1, 'a/b', "\u{e9}\u{1f600}", "q\"\\\n\u{1}", [1, 'a', [null]], ['a' => 1, "\u{e9}" => ['b' => []]]]),
    'valid' => $valid,
], JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_PRESERVE_ZERO_FRACTION);
file_put_contents(dirname(__DIR__).'/tests/fixtures/php-reference.json', $json."\n");
echo count($scenarios).' scenarios, '.count($valid).' validations, '.strlen($json)." bytes, from $commit\n";
