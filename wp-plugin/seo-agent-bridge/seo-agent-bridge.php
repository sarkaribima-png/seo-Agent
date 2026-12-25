<?php
/**
 * Plugin Name: SEO Agent Bridge
 * Description: Secure REST endpoints for the SEO agent: page audit, AIOSEO title/meta with backup, and reversible changes rendered at display time (schema, sections, links, image alt text, headings, social tags, canonical, redirects). Page content is never overwritten.
 * Version: 0.5.0
 * Requires PHP: 7.4
 */
if (!defined('ABSPATH')) exit;

final class SAB {
    const NS = 'seo-agent/v1';
    const BACKUP_META = '_sab_backups';
    const MODS_META = '_sab_mods';
    const REDIRECTS = 'sab_redirects';
    /** Changes of the finished page (kind 'tech'), plus the two older kinds the agent uses for its schema and link fixes. */
    const TECH = ['social_tags', 'headings_fix', 'schema_add', 'link_fix', 'link_add', 'noindex_add', 'viewport_add', 'canonical_set', 'noindex_remove', 'mixed_https'];

    static function init() {
        add_action('rest_api_init', [__CLASS__, 'routes']);
        add_action('wp_head', [__CLASS__, 'print_schema'], 99);
        add_filter('the_content', [__CLASS__, 'render_content'], 999);
        add_action('template_redirect', [__CLASS__, 'start_page'], 0);
        add_action('init', function () { self::redirect(false); }, 1);
        add_action('template_redirect', function () { if (is_404()) self::redirect(true); }, -10);
    }

    static function routes() {
        $can_read  = function () { return current_user_can('edit_pages'); };
        $can_write = function (WP_REST_Request $r) { $id = (int)$r['post_id']; return $id && current_user_can('edit_post', $id); };
        register_rest_route(self::NS, '/ping', ['methods' => 'GET', 'permission_callback' => $can_read,
            'callback' => function () { return ['ok' => true, 'version' => '0.5.0', 'mods' => true, 'alt' => true, 'after_heading' => true, 'tech' => self::TECH, 'redirects' => current_user_can('manage_options'), 'aioseo' => self::aioseo_ready()]; }]);
        register_rest_route(self::NS, '/audit/(?P<post_id>\d+)', ['methods' => 'GET', 'permission_callback' => $can_read, 'callback' => [__CLASS__, 'audit']]);
        register_rest_route(self::NS, '/missing-meta', ['methods' => 'GET', 'permission_callback' => $can_read, 'callback' => [__CLASS__, 'missing_meta']]);
        register_rest_route(self::NS, '/seo/(?P<post_id>\d+)', ['methods' => 'POST', 'permission_callback' => $can_write, 'callback' => [__CLASS__, 'set_seo']]);
        register_rest_route(self::NS, '/mod/(?P<post_id>\d+)', ['methods' => 'POST', 'permission_callback' => $can_write, 'callback' => [__CLASS__, 'add_mod']]);
        register_rest_route(self::NS, '/mod-rollback/(?P<post_id>\d+)', ['methods' => 'POST', 'permission_callback' => $can_write, 'callback' => [__CLASS__, 'rollback_mod']]);
        register_rest_route(self::NS, '/mods/(?P<post_id>\d+)', ['methods' => 'GET', 'permission_callback' => $can_read, 'callback' => function (WP_REST_Request $r) { return ['mods' => self::mods((int)$r['post_id'])]; }]);
        $can_site = function () { return current_user_can('manage_options'); };      // redirects concern the whole website
        register_rest_route(self::NS, '/redirects', ['methods' => 'POST', 'permission_callback' => $can_site, 'callback' => [__CLASS__, 'add_redirect']]);
        register_rest_route(self::NS, '/redirects-rollback', ['methods' => 'POST', 'permission_callback' => $can_site, 'callback' => [__CLASS__, 'remove_redirect']]);
        register_rest_route(self::NS, '/rollback/(?P<post_id>\d+)', ['methods' => 'POST', 'permission_callback' => $can_write, 'callback' => [__CLASS__, 'rollback']]);
    }

    static function aioseo_ready() { global $wpdb; return (bool)$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s', $wpdb->prefix . 'aioseo_posts')); }
    static function table() { global $wpdb; return $wpdb->prefix . 'aioseo_posts'; }

    static function get_seo($id) {
        global $wpdb; if (!self::aioseo_ready()) return ['title' => '', 'description' => ''];
        $r = $wpdb->get_row($wpdb->prepare('SELECT title, description FROM ' . self::table() . ' WHERE post_id=%d', $id), ARRAY_A);
        return ['title' => (string)($r['title'] ?? ''), 'description' => (string)($r['description'] ?? '')];
    }

    static function write_seo($id, $title, $desc) {
        global $wpdb; $t = self::table();
        $exists = $wpdb->get_var($wpdb->prepare("SELECT id FROM $t WHERE post_id=%d", $id));
        $now = current_time('mysql', true);
        if ($exists) $ok = $wpdb->update($t, ['title' => $title, 'description' => $desc, 'updated' => $now], ['post_id' => $id]);
        else $ok = $wpdb->insert($t, ['post_id' => $id, 'title' => $title, 'description' => $desc, 'created' => $now, 'updated' => $now]);
        if ($ok === false) return new WP_Error('sab_db', $wpdb->last_error, ['status' => 500]);
        clean_post_cache($id); do_action('litespeed_purge_post', $id);
        return true;
    }

    static function set_seo(WP_REST_Request $r) {
        $id = (int)$r['post_id']; $p = $r->get_json_params();
        $title = isset($p['title']) ? sanitize_text_field($p['title']) : null;
        $desc  = isset($p['description']) ? sanitize_text_field($p['description']) : null;
        if ($title === null || $desc === null) return new WP_Error('sab_args', 'title and description required', ['status' => 400]);
        if (mb_strlen($title) > 70 || mb_strlen($desc) > 170) return new WP_Error('sab_len', 'too long', ['status' => 400]);
        $old = self::get_seo($id);
        $b = get_post_meta($id, self::BACKUP_META, true); if (!is_array($b)) $b = [];
        $bid = count($b) + 1; $b[] = ['id' => $bid, 'ts' => time(), 'user' => get_current_user_id(), 'old' => $old, 'new' => ['title' => $title, 'description' => $desc]];
        update_post_meta($id, self::BACKUP_META, array_slice($b, -50));
        $w = self::write_seo($id, $title, $desc); if (is_wp_error($w)) return $w;
        return ['ok' => true, 'backup_id' => $bid, 'old' => $old, 'new' => self::get_seo($id)];
    }

    static function rollback(WP_REST_Request $r) {
        $id = (int)$r['post_id']; $bid = (int)($r->get_json_params()['backup_id'] ?? 0);
        $b = get_post_meta($id, self::BACKUP_META, true); if (!is_array($b)) $b = [];
        foreach ($b as $row) if ($row['id'] === $bid) {
            $w = self::write_seo($id, $row['old']['title'], $row['old']['description']); if (is_wp_error($w)) return $w;
            return ['ok' => true, 'restored' => $row['old']];
        }
        return new WP_Error('sab_nf', 'backup not found', ['status' => 404]);
    }


    /* ---------- v0.3: reversible additions, rendered at display time ---------- */
    static function mods($id) { $m = get_post_meta($id, self::MODS_META, true); return is_array($m) ? $m : []; }
    static function active($id, $kind) { return array_values(array_filter(self::mods($id), function ($m) use ($kind) { return !empty($m['active']) && $m['kind'] === $kind; })); }
    static function purge($id) { clean_post_cache($id); do_action('litespeed_purge_post', $id); if (function_exists('rocket_clean_post')) rocket_clean_post($id); }

    static function add_mod(WP_REST_Request $r) {
        $id = (int)$r['post_id']; $p = $r->get_json_params(); $kind = $p['kind'] ?? '';
        if (!get_post($id)) return new WP_Error('sab_nf', 'post not found', ['status' => 404]);
        $data = self::clean_mod($kind, $p);
        if (is_wp_error($data)) return $data;
        if ($kind === 'tech' && $data['fix_type'] === 'noindex_add' && (int)get_option('page_on_front') === $id) return new WP_Error('sab_rule', 'the home page cannot be hidden', ['status' => 400]);
        $all = self::mods($id); $next = 1; foreach ($all as $m) $next = max($next, (int)$m['id'] + 1);
        $all[] = ['id' => $next, 'kind' => $kind, 'data' => $data, 'ts' => time(), 'user' => get_current_user_id(), 'active' => true];
        update_post_meta($id, self::MODS_META, array_slice($all, -200)); self::purge($id);
        return ['ok' => true, 'mod_id' => $next, 'backup_id' => $next];
    }

    static function clean_mod($kind, $p) {
        if ($kind === 'schema') {
            $ld = $p['json_ld'] ?? null; if (!is_array($ld) || (empty($ld['@type']) && (empty($ld['@graph']) || !is_array($ld['@graph'])))) return new WP_Error('sab_args', 'json_ld with @type or @graph required', ['status' => 400]);
            if (empty($ld['@context'])) $ld = ['@context' => 'https://schema.org'] + $ld;
            $j = wp_json_encode($ld); if (strlen($j) > 20000) return new WP_Error('sab_len', 'schema too large', ['status' => 400]);
            if (preg_match('/aggregaterating|ratingvalue|reviewcount|"@type"\s*:\s*"review"/i', $j)) return new WP_Error('sab_rule', 'rating/review schema is not allowed', ['status' => 400]);
            return ['json_ld' => $ld];
        }
        if ($kind === 'section') {
            $html = trim((string)($p['html'] ?? '')); if ($html === '' || strlen($html) > 12000) return new WP_Error('sab_args', 'section html required (max 12000 chars)', ['status' => 400]);
            $html = wp_kses_post($html);
            if (preg_match('/guarantee|100%|painless|scarless/i', wp_strip_all_tags($html))) return new WP_Error('sab_rule', 'risky claim in section', ['status' => 400]);
            $pos = self::clean_position($p['position'] ?? null); if (is_wp_error($pos)) return $pos;
            return ['html' => $html, 'position' => $pos];
        }
        if ($kind === 'link') {
            $a = trim(wp_strip_all_tags((string)($p['anchor'] ?? ''))); $u = esc_url_raw((string)($p['url'] ?? ''));
            if (mb_strlen($a) < 2 || mb_strlen($a) > 80 || !$u) return new WP_Error('sab_args', 'anchor and url required', ['status' => 400]);
            $h1 = strtolower(preg_replace('/^www\./', '', (string)parse_url(home_url(), PHP_URL_HOST))); $h2 = strtolower(preg_replace('/^www\./', '', (string)parse_url($u, PHP_URL_HOST)));
            if ($h1 !== $h2) return new WP_Error('sab_rule', 'links must stay on this site', ['status' => 400]);
            return ['anchor' => $a, 'url' => $u];
        }
        if ($kind === 'alt') {
            $items = $p['items'] ?? null;
            if (!is_array($items) || !$items || count($items) > 30) return new WP_Error('sab_args', 'items required (1 to 30 images)', ['status' => 400]);
            $out = [];
            foreach ($items as $it) {
                $src = esc_url_raw((string)($it['src'] ?? '')); $alt = trim(sanitize_text_field((string)($it['alt'] ?? '')));
                if (self::img_key($src) === '' || mb_strlen($alt) < 4 || mb_strlen($alt) > 125) return new WP_Error('sab_args', 'each item needs an image src and an alt of 4 to 125 characters', ['status' => 400]);
                if (preg_match('/guarantee|100%|painless|scarless|best (doctor|surgeon|clinic)|before and after|\.(jpe?g|png|webp|gif)\b/i', $alt)) return new WP_Error('sab_rule', 'risky claim or file name in alt text', ['status' => 400]);
                $out[] = ['src' => $src, 'alt' => $alt];
            }
            return ['items' => $out];
        }
        if ($kind === 'tech') return self::clean_tech($p);
        return new WP_Error('sab_args', 'kind must be schema, section, link, alt or tech', ['status' => 400]);
    }

    /** position: 'before_faq' | 'after_faq' | 'end' | ['after_heading' => 'Heading text', 'occurrence' => 1] */
    static function clean_position($pos) {
        if (is_array($pos)) {
            $h = trim(wp_strip_all_tags((string)($pos['after_heading'] ?? '')));
            if ($h === '' || mb_strlen($h) > 200) return new WP_Error('sab_args', 'after_heading needs the heading text (max 200 chars)', ['status' => 400]);
            $o = ['after_heading' => $h]; $occ = max(1, min(20, (int)($pos['occurrence'] ?? 1))); if ($occ > 1) $o['occurrence'] = $occ;
            return $o;
        }
        return in_array($pos, ['before_faq', 'after_faq', 'end'], true) ? $pos : 'before_faq';
    }

    static function rollback_mod(WP_REST_Request $r) {
        $id = (int)$r['post_id']; $mid = (int)($r->get_json_params()['mod_id'] ?? $r->get_json_params()['backup_id'] ?? 0);
        $all = self::mods($id); $hit = false;
        foreach ($all as &$m) if ((int)$m['id'] === $mid) { $m['active'] = false; $m['off'] = time(); $hit = true; }
        unset($m);
        if (!$hit) return new WP_Error('sab_nf', 'change not found', ['status' => 404]);
        update_post_meta($id, self::MODS_META, $all); self::purge($id);
        return ['ok' => true, 'removed' => $mid];
    }

    /* ---------- v0.5: changes of the finished page (kind 'tech') ---------- */
    static function host($u) { return strtolower(preg_replace('/^www\./i', '', (string)parse_url((string)$u, PHP_URL_HOST))); }
    static function own($u) { return is_string($u) && preg_match('#^https?://[^\s"\'<>]+$#', $u) && self::host($u) === self::host(home_url()); }

    /** Nothing is taken over as raw HTML: only known names, plain text and addresses, and the tags are built here. */
    static function clean_tech($p) {
        $ft = $p['fix_type'] ?? ''; $d = is_array($p['data'] ?? null) ? $p['data'] : []; $bad = function ($m) { return new WP_Error('sab_args', $m, ['status' => 400]); };
        if (!in_array($ft, self::TECH, true) || in_array($ft, ['schema_add', 'link_add'], true)) return $bad('unknown fix type');
        if ($ft === 'social_tags') {
            $ok = ['og:title', 'og:description', 'og:image', 'og:url', 'og:type', 'twitter:card']; $out = [];
            foreach ((array)($d['tags'] ?? []) as $t) {
                $n = $t[1] ?? ''; $v = $t[2] ?? null; if (!in_array($n, $ok, true) || !is_string($v)) return $bad('unknown social tag');
                $v = trim(wp_strip_all_tags($v)); if ($v === '' || mb_strlen($v) > 500) return $bad('social tag is empty or too long');
                if ($n === 'og:url' && !self::own($v)) return $bad('og:url must be on this site');
                if ($n === 'og:image' && !preg_match('#^https?://[^\s"\'<>]+$#', $v)) return $bad('bad picture address');
                $out[] = [strpos($n, 'og:') === 0 ? 'property' : 'name', $n, $v];
            }
            return $out ? ['fix_type' => $ft, 'tags' => $out] : $bad('no social tags');
        }
        if ($ft === 'headings_fix') {
            $out = []; foreach ((array)($d['changes'] ?? []) as $c) {
                if (!is_string($c['text'] ?? null) || !preg_match('/^h[1-6]$/', $c['from'] ?? '') || !preg_match('/^(h[1-6]|div)$/', $c['to'] ?? '')) return $bad('bad heading change');
                $out[] = ['text' => mb_substr($c['text'], 0, 500), 'from' => $c['from'], 'to' => $c['to'], 'nth' => max(0, min(99, (int)($c['nth'] ?? 0)))];
            }
            return $out && count($out) <= 20 ? ['fix_type' => $ft, 'changes' => $out] : $bad('1 to 20 heading changes');
        }
        if ($ft === 'link_fix') {
            $out = []; foreach ((array)($d['links'] ?? []) as $l) { $to = $l['to'] ?? null; if (!self::own($l['from'] ?? '') || ($to !== null && !self::own($to))) return $bad('links must stay on this site'); $out[] = ['from' => $l['from'], 'to' => $to]; }
            return $out && count($out) <= 20 ? ['fix_type' => $ft, 'links' => $out] : $bad('1 to 20 links');
        }
        if ($ft === 'canonical_set') {
            $u = preg_match('/^\s*<link\b[^>]*\bhref=(["\'])(.*?)\1[^>]*>\s*$/i', (string)($p['after'] ?? ''), $m) ? html_entity_decode($m[2], ENT_QUOTES) : '';
            return self::own($u) ? ['fix_type' => $ft, 'href' => $u] : $bad('canonical must be on this site');
        }
        return ['fix_type' => $ft];
    }

    static function start_page() {
        if (is_admin() || is_feed() || !is_singular()) return; $id = get_queried_object_id(); $mods = $id ? self::active($id, 'tech') : [];
        if (!$mods) return; $url = get_permalink($id); $home = home_url();
        ob_start(function ($h) use ($mods, $url, $home) { try { return self::render_page($h, $mods, $url, $home); } catch (\Throwable $e) { return $h; } });      // a problem here must never cost the visitor the page
    }

    /** Applies the changes to the whole page. Any step that fails leaves the page as it was. Pure function. */
    static function render_page($h, $mods, $url, $home) {
        if (!is_string($h) || stripos($h, '</head>') === false) return $h;
        foreach ($mods as $m) { $n = self::tech_apply($h, $m['data'], $url, $home); if (is_string($n) && $n !== '') $h = $n; }
        return $h;
    }
    static function in_head($h, $tag) { $i = stripos($h, '</head>'); return substr($h, 0, $i) . $tag . "\n" . substr($h, $i); }
    /** Runs $fn on the page without scripts, styles and comments. */
    static function outside($h, $fn) {
        $parts = preg_split('#(<script\b.*?</script\s*>|<style\b.*?</style\s*>|<!--.*?-->)#is', $h, -1, PREG_SPLIT_DELIM_CAPTURE); if ($parts === false) return $h;
        foreach ($parts as $i => $p) if ($i % 2 === 0) { $n = $fn($p); if (is_string($n)) $parts[$i] = $n; }
        return implode('', $parts);
    }
    static function attr($tag, $name) { return preg_match('/\s' . $name . '\s*=\s*(?:"([^"]*)"|\'([^\']*)\')/i', $tag, $m) ? html_entity_decode($m[1] !== '' ? $m[1] : ($m[2] ?? ''), ENT_QUOTES | ENT_HTML5, 'UTF-8') : null; }

    static function tech_apply($h, $d, $url, $home) {
        $canon = '/<link\b(?=[^>]*\brel=["\']canonical["\'])[^>]*>/i'; $robots = '/<meta\b(?=[^>]*\bname=["\']robots["\'])[^>]*>/i';
        switch ($d['fix_type']) {
            case 'social_tags':
                $have = []; if (preg_match_all('/<meta\b[^>]*>/i', $h, $all)) foreach ($all[0] as $t) if (trim((string)self::attr($t, 'content')) !== '') $have[strtolower((string)(self::attr($t, 'property') ?? self::attr($t, 'name')))] = true;
                $add = ''; foreach ($d['tags'] as $t) if (empty($have[$t[1]])) $add .= '<meta ' . $t[0] . '="' . $t[1] . '" content="' . esc_attr($t[2]) . "\">\n";
                return $add === '' ? $h : self::in_head($h, rtrim($add));
            case 'noindex_add': return self::in_head($h, '<meta name="robots" content="noindex,follow" data-sab="noindex">');
            case 'noindex_remove': return preg_replace_callback($robots, function ($m) { return stripos($m[0], 'noindex') !== false ? '' : $m[0]; }, $h);
            case 'viewport_add': return preg_match('/<meta\b[^>]*\bname=["\']viewport["\']/i', $h) ? $h : self::in_head($h, '<meta name="viewport" content="width=device-width, initial-scale=1">');
            case 'canonical_set': return self::in_head((string)preg_replace($canon, '', $h), '<link rel="canonical" href="' . esc_url($d['href']) . '">');
            case 'mixed_https':
                $own = preg_quote(self::host($home), '#');
                return self::outside($h, function ($p) use ($own) { return preg_replace_callback('#\s(?:src|href|data-src|data-srcset|srcset|poster|content|action)\s*=\s*(["\'])[^"\']*?\1#i', function ($m) use ($own) { return preg_replace('#http://((?:www\.)?' . $own . ')(?=[/"\'\s?\#,]|$)#i', 'https://$1', $m[0]); }, $p); });
            case 'headings_fix':
                $seen = []; return self::outside($h, function ($p) use ($d, &$seen) {
                    return preg_replace_callback('#<h([1-6])\b((?:"[^"]*"|\'[^\']*\'|[^\'">])*)>(.*?)</h\1\s*>#is', function ($m) use ($d, &$seen) {
                        $t = self::norm_text(preg_replace('/<[^>]+>/', ' ', $m[3])); $k = 'h' . $m[1] . '|' . $t; $n = $seen[$k] ?? 0; $seen[$k] = $n + 1;
                        foreach ($d['changes'] as $c) if ($c['from'] === 'h' . $m[1] && $c['nth'] === $n && self::norm_text($c['text']) === $t) return '<' . $c['to'] . ' data-sab-was="h' . $m[1] . '"' . $m[2] . '>' . $m[3] . '</' . $c['to'] . '>';
                        return $m[0];
                    }, $p);
                });
            case 'link_fix':
                return self::outside($h, function ($p) use ($d, $url) {
                    return preg_replace_callback('#(<a\b(?:"[^"]*"|\'[^\']*\'|[^\'">])*>)(.*?)</a\s*>#is', function ($m) use ($d, $url) {
                        $href = self::attr($m[1], 'href'); if ($href === null || $href === '') return $m[0]; $full = self::abs_url($href, $url);
                        foreach ($d['links'] as $l) if (self::same_url($full, $l['from'])) {
                            if ($l['to'] === null) return '<span data-sab="unlinked">' . $m[2] . '</span>';
                            $f = parse_url($full, PHP_URL_FRAGMENT); $to = esc_url($l['to'] . ($f ? '#' . $f : ''));
                            return preg_replace_callback('/\shref\s*=\s*(?:"[^"]*"|\'[^\']*\')/i', function () use ($to) { return ' data-sab="link" href="' . $to . '"'; }, $m[1], 1) . $m[2] . '</a>';
                        }
                        return $m[0];
                    }, $p);
                });
        }
        return $h;
    }

    static function same_url($a, $b) {
        $f = function ($u) { $p = parse_url($u); return [strtolower(preg_replace('/^www\./i', '', $p['host'] ?? '')), ($p['path'] ?? '') === '' ? '/' : $p['path'], $p['query'] ?? '']; };
        return parse_url($a) !== false && parse_url($b) !== false && $f($a) === $f($b);
    }
    /** Full address of a link on the page $page. Pure function. */
    static function abs_url($h, $page) {
        $h = trim($h); if (preg_match('#^[a-z][a-z0-9+.-]*:#i', $h)) return $h; $p = parse_url($page); $root = ($p['scheme'] ?? 'https') . '://' . ($p['host'] ?? '') . (isset($p['port']) ? ':' . $p['port'] : ''); $path = $p['path'] ?? '/';
        if (strpos($h, '//') === 0) return ($p['scheme'] ?? 'https') . ':' . $h;
        if ($h[0] === '#') return $root . $path . $h; if ($h[0] === '?') return $root . $path . $h;
        if ($h[0] !== '/') $h = preg_replace('#[^/]*$#', '', $path) . $h;
        preg_match('/^([^?#]*)(.*)$/s', $h, $m); $out = []; foreach (explode('/', $m[1]) as $i => $x) { if ($x === '..') { if (count($out) > 1) array_pop($out); } elseif ($x !== '.') $out[] = $x; }
        if (preg_match('#(^|/)\.\.?$#', $m[1])) $out[] = '';
        return $root . '/' . ltrim(implode('/', $out), '/') . $m[2];
    }

    /* ---------- v0.5: redirects ---------- */
    static function redirects() { $r = get_option(self::REDIRECTS, []); return is_array($r) ? $r : []; }
    static function path_key($p) { return strtolower(trim(rawurldecode((string)$p), '/')); }
    /** The active redirect for this path, or null. Pure function. */
    static function match_redirect($rows, $path, $on404) {
        $k = self::path_key($path); if ($k === '') return null;
        foreach ($rows as $r) if (!empty($r['active']) && !empty($r['only_404']) === (bool)$on404 && self::path_key($r['from']) === $k) return $r;
        return null;
    }
    /** Why this redirect is not possible, or ''. Pure function. */
    static function redirect_problem($rows, $from, $to) {
        if (!is_string($from) || !preg_match('#^/[A-Za-z0-9/_.~-]+$#', $from) || self::path_key($from) === '') return 'bad old address';
        if (preg_match('#^/+(wp-admin|wp-login|wp-json|wp-content|wp-includes|wp-cron|xmlrpc)#i', $from)) return 'this address belongs to WordPress';
        if (!self::own($to)) return 'the new address must be on this site';
        $a = self::path_key($from); $b = self::path_key((string)parse_url($to, PHP_URL_PATH)); if ($a === $b) return 'the old and the new address are the same';
        foreach ($rows as $r) if (!empty($r['active'])) {
            if (self::path_key($r['from']) === $a) return 'there is already a redirect for this address';
            if (self::path_key($r['from']) === $b || self::path_key((string)parse_url($r['to'], PHP_URL_PATH)) === $a) return 'this would run into another redirect';
        }
        return count($rows) >= 500 ? 'too many redirects' : '';
    }
    static function add_redirect(WP_REST_Request $r) {
        $p = $r->get_json_params(); $rows = self::redirects(); $why = self::redirect_problem($rows, $p['from'] ?? null, $p['to'] ?? null);
        if ($why !== '') return new WP_Error('sab_rule', $why, ['status' => 400]);
        $id = 1; foreach ($rows as $x) $id = max($id, (int)$x['id'] + 1);
        $rows[] = ['id' => $id, 'from' => $p['from'], 'to' => esc_url_raw($p['to']), 'only_404' => !empty($p['only_404']), 'ts' => time(), 'user' => get_current_user_id(), 'active' => true];
        update_option(self::REDIRECTS, $rows, true); do_action('litespeed_purge_url', $p['from']); return ['ok' => true, 'mod_id' => $id];
    }
    static function remove_redirect(WP_REST_Request $r) {
        $id = (int)($r->get_json_params()['id'] ?? 0); $rows = self::redirects(); $hit = false;
        foreach ($rows as &$x) if ((int)$x['id'] === $id) { $x['active'] = false; $x['off'] = time(); $hit = true; } unset($x);
        if (!$hit) return new WP_Error('sab_nf', 'redirect not found', ['status' => 404]);
        update_option(self::REDIRECTS, $rows, true); return ['ok' => true, 'removed' => $id];
    }
    static function redirect($on404) {
        if (is_admin() || (defined('REST_REQUEST') && REST_REQUEST) || (defined('DOING_CRON') && DOING_CRON) || !in_array($_SERVER['REQUEST_METHOD'] ?? '', ['GET', 'HEAD'], true)) return;
        $rows = self::redirects(); if (!$rows) return; $u = explode('?', (string)($_SERVER['REQUEST_URI'] ?? ''), 2); $r = self::match_redirect($rows, $u[0], $on404); if (!$r) return;
        wp_redirect($r['to'] . (!empty($u[1]) && strpos($r['to'], '?') === false ? '?' . $u[1] : ''), 301, 'SEO Agent Bridge'); exit;
    }

    static function print_schema() {
        if (is_admin() || !is_singular()) return; $id = get_queried_object_id(); if (!$id) return;
        foreach (self::active($id, 'schema') as $m)
            echo "\n<script type=\"application/ld+json\" data-sab=\"" . (int)$m['id'] . "\">" . wp_json_encode($m['data']['json_ld'], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_HEX_TAG) . "</script>\n";
    }

    static function render_content($content) {
        if (is_admin() || !is_singular() || (defined('REST_REQUEST') && REST_REQUEST) || doing_filter('get_the_excerpt') || doing_action('wp_head')) return $content;
        $id = get_queried_object_id(); if (!$id || (int)get_the_ID() !== (int)$id) return $content;
        foreach (self::active($id, 'section') as $m) if (strpos($content, 'data-sab="' . (int)$m['id'] . '"') === false) $content = self::inject_section($content, $m['data']['html'], (int)$m['id'], $m['data']['position'] ?? 'before_faq');
        foreach (self::active($id, 'link') as $m) if (strpos($content, 'data-sab="' . (int)$m['id'] . '"') === false) $content = self::link_first($content, $m['data']['anchor'], $m['data']['url'], (int)$m['id']);
        foreach (self::active($id, 'alt') as $m) if (strpos($content, 'data-sab="' . (int)$m['id'] . '"') === false) $content = self::alt_apply($content, $m['data']['items'], (int)$m['id']);
        return $content;
    }

    /** Put the new section before the FAQ, after the FAQ section, or at the end. Pure function. */
    static function inject_section($html, $section, $mid, $pos = 'before_faq') {
        $block = '<section class="sab-section" data-sab="' . (int)$mid . '">' . $section . '</section>';
        if (is_array($pos)) return self::inject_after_heading($html, $block, $pos);
        if ($pos === 'end') return $html . $block;
        if (!preg_match('/<h([1-6])[^>]*>(?:(?!<\/h[1-6]>).){0,200}?(frequently asked|faq)/is', $html, $m, PREG_OFFSET_CAPTURE)) return $html . $block;
        $start = $m[0][1];
        if ($pos === 'after_faq') {
            // the FAQ section ends where the next heading of the same or higher level starts (the questions inside are usually lower level)
            $lvl = (int)$m[1][0]; $from = $start + strlen($m[0][0]);
            if (preg_match('/<h([1-' . $lvl . '])[\s>]/i', $html, $n, PREG_OFFSET_CAPTURE, $from)) return substr($html, 0, $n[0][1]) . $block . substr($html, $n[0][1]);
            return $html . $block;
        }
        return substr($html, 0, $start) . $block . substr($html, $start);
    }

    static function norm_text($s) {
        $s = html_entity_decode(wp_strip_all_tags((string)$s), ENT_QUOTES | ENT_HTML5, 'UTF-8');
        return mb_strtolower(trim(preg_replace('/\s+/u', ' ', str_replace("\xC2\xA0", ' ', $s))));
    }

    /** Move $pos back out of up to $levels wrapper tags (div / section) that open right before it, so the block sits beside the old content, not inside a widget. */
    static function step_out($html, $pos, $levels = 3) {
        for ($i = 0; $i < $levels; $i++) {
            $from = max(0, $pos - 400); $tail = substr($html, $from, $pos - $from);
            if (preg_match('/<(div|section)\b[^>]*>\s*$/i', $tail, $w, PREG_OFFSET_CAPTURE)) $pos = $from + $w[0][1]; else break;
        }
        return $pos;
    }

    /** Put the block after the chosen heading's whole section (before the next heading of the same or a higher level).
     *  Exact heading text first; otherwise a heading that contains the text, but only if exactly one does. If the heading is not found the content is returned
     *  unchanged, so the agent's live check fails and it rolls the change back with a clear message. Pure function. */
    static function inject_after_heading($html, $block, $pos) {
        if (!preg_match_all('/<h([1-6])\b[^>]*>(.*?)<\/h\1>/is', $html, $all, PREG_SET_ORDER | PREG_OFFSET_CAPTURE)) return $html;
        $want = self::norm_text($pos['after_heading']); $occ = max(1, (int)($pos['occurrence'] ?? 1)); $exact = []; $part = [];
        foreach ($all as $m) { $t = self::norm_text($m[2][0]); if ($t === $want) $exact[] = $m; elseif ($want !== '' && mb_strpos($t, $want) !== false) $part[] = $m; }
        if ($exact) $hit = $exact[$occ - 1] ?? null; else $hit = (count($part) === 1 && $occ === 1) ? $part[0] : null;
        if (!$hit) return $html;
        $lvl = (int)$hit[1][0]; $from = $hit[0][1] + strlen($hit[0][0]); $at = strlen($html);
        if (preg_match('/<h([1-' . $lvl . '])[\s>]/i', $html, $n, PREG_OFFSET_CAPTURE, $from)) $at = self::step_out($html, $n[0][1], 3);
        return substr($html, 0, $at) . $block . substr($html, $at);
    }

    /** Stable key for an image file: file name without folders, query, size suffix (-300x200) and extension. */
    static function img_key($src) {
        $f = strtolower(basename((string)parse_url(html_entity_decode((string)$src), PHP_URL_PATH)));
        return preg_replace('/-\d{2,4}x\d{2,4}$/', '', preg_replace('/\.[a-z0-9]{2,5}$/', '', $f));
    }

    /** Fill EMPTY alt attributes of <img> tags whose file matches an item. Never overwrites an alt that already has text. Skips script, style and comments. Pure function. */
    static function alt_apply($html, $items, $mid) {
        $want = [];
        foreach ((array)$items as $it) { $k = self::img_key($it['src'] ?? ''); $a = trim(preg_replace('/\s+/', ' ', (string)($it['alt'] ?? ''))); if ($k !== '' && $a !== '' && !isset($want[$k])) $want[$k] = $a; }
        if (!$want) return $html;
        $parts = preg_split('#(<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->)#is', $html, -1, PREG_SPLIT_DELIM_CAPTURE);
        foreach ($parts as $i => $part) {
            if ($i % 2 === 1) continue;
            $parts[$i] = preg_replace_callback('/<img\b[^>]*>/i', function ($m) use ($want, $mid) {
                $tag = $m[0];
                if (preg_match('/\salt\s*=\s*(?:"([^"]*)"|\'([^\']*)\')/i', $tag, $a) && trim($a[1] . ($a[2] ?? '')) !== '') return $tag;
                $keys = [];
                foreach (['src', 'data-src', 'data-lazy-src', 'data-original'] as $at) if (preg_match('/\s' . $at . '\s*=\s*(?:"([^"]*)"|\'([^\']*)\')/i', $tag, $v)) $keys[] = self::img_key($v[1] !== '' ? $v[1] : ($v[2] ?? ''));
                foreach (['srcset', 'data-srcset'] as $at) if (preg_match('/\s' . $at . '\s*=\s*"([^"]*)"/i', $tag, $v)) foreach (explode(',', $v[1]) as $c) { $u = preg_split('/\s+/', trim($c)); if ($u && $u[0] !== '') $keys[] = self::img_key($u[0]); }
                $alt = null; foreach ($keys as $k) if ($k !== '' && isset($want[$k])) { $alt = $want[$k]; break; }
                if ($alt === null) return $tag;
                $base = preg_replace('/\s+alt\s*=\s*(?:"[^"]*"|\'[^\']*\')/i', '', $tag, 1);
                $base = preg_replace('/\s+alt(?=[\s\/>])(?!\s*=)/i', '', $base, 1);
                $self = (bool)preg_match('#/>$#', rtrim($base)); $base = rtrim(preg_replace('#/?>$#', '', rtrim($base)));
                return $base . ' alt="' . esc_attr($alt) . '" data-sab="' . (int)$mid . '"' . ($self ? ' />' : '>');
            }, $part);
        }
        return implode('', $parts);
    }

    /** Link the first plain-text occurrence of $anchor (never inside links, headings, buttons or scripts). Pure function. */
    static function link_first($html, $anchor, $url, $mid) {
        $skiptags = ['a', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'button', 'script', 'style', 'textarea', 'select', 'option', 'svg', 'noscript'];
        $parts = preg_split('/(<[^>]*>)/', $html, -1, PREG_SPLIT_DELIM_CAPTURE); $skip = 0; $done = false;
        $re = '/(?<![\w-])(' . preg_quote($anchor, '/') . ')(?![\w-])/iu';
        foreach ($parts as $i => $tok) {
            if ($tok === '') continue;
            if ($tok[0] === '<') {
                if (preg_match('#^<\s*(/?)\s*([a-z0-9]+)#i', $tok, $m) && in_array(strtolower($m[2]), $skiptags, true)) {
                    if ($m[1] === '/') $skip = max(0, $skip - 1); elseif (substr($tok, -2) !== '/>') $skip++;
                }
                continue;
            }
            if ($done || $skip > 0 || !preg_match($re, $tok)) continue;
            $parts[$i] = preg_replace_callback($re, function ($m) use ($url, $mid) { return '<a href="' . esc_url($url) . '" data-sab="' . (int)$mid . '">' . $m[1] . '</a>'; }, $tok, 1);
            $done = true;
        }
        return $done ? implode('', $parts) : $html;
    }

    static function missing_meta(WP_REST_Request $r) {
        $q = new WP_Query(['post_type' => ['page', 'post'], 'post_status' => 'publish', 'posts_per_page' => 500, 'fields' => 'ids', 'no_found_rows' => true]);
        $out = [];
        foreach ($q->posts as $id) { $s = self::get_seo($id);
            if ($s['title'] === '' || $s['description'] === '') $out[] = ['post_id' => $id, 'url' => get_permalink($id), 'has_title' => $s['title'] !== '', 'has_description' => $s['description'] !== '']; }
        return ['count' => count($out), 'items' => $out];
    }

    static function walk($els, &$acc) {
        foreach ((array)$els as $e) {
            $wt = $e['widgetType'] ?? ''; $s = $e['settings'] ?? [];
            if ($wt === 'heading') { $acc['headings'][] = ['level' => strtolower($s['header_size'] ?? 'h2'), 'text' => trim(wp_strip_all_tags($s['title'] ?? ''))]; }
            if ($wt === 'image') { $acc['images']++; if (empty($s['image']['alt']) && empty(get_post_meta((int)($s['image']['id'] ?? 0), '_wp_attachment_image_alt', true))) $acc['images_no_alt']++; }
            foreach (['editor', 'html'] as $k) if (!empty($s[$k]) && is_string($s[$k])) {
                $acc['text'] .= ' ' . $s[$k];
                if (preg_match_all('#<script[^>]+application/ld\+json[^>]*>(.*?)</script>#is', $s[$k], $m)) foreach ($m[1] as $j) {
                    $d = json_decode($j, true); $acc['schema'][] = ['valid' => $d !== null, 'has_aggregate_rating' => stripos($j, 'AggregateRating') !== false];
                }
            }
            if (!empty($e['elements'])) self::walk($e['elements'], $acc);
        }
    }

    static function audit(WP_REST_Request $r) {
        $id = (int)$r['post_id']; $p = get_post($id); if (!$p) return new WP_Error('sab_nf', 'not found', ['status' => 404]);
        $acc = ['headings' => [], 'images' => 0, 'images_no_alt' => 0, 'text' => '', 'schema' => []];
        $raw = get_post_meta($id, '_elementor_data', true);
        $data = is_string($raw) ? json_decode($raw, true) : $raw;
        if (is_array($data)) self::walk($data, $acc); else $acc['text'] = $p->post_content;
        $txt = wp_strip_all_tags($acc['text']); $h = $acc['headings'];
        $count = function ($lvl) use ($h) { return count(array_filter($h, function ($x) use ($lvl) { return $x['level'] === $lvl; })); };
        preg_match_all('/(100%|guarantee|painless|scarless|USFDA|FDA[- ]approved|NABH)/i', $txt, $cl);
        $seo = self::get_seo($id);
        return ['post_id' => $id, 'url' => get_permalink($id), 'title' => $seo['title'], 'description' => $seo['description'],
            'builder' => is_array($data) ? 'elementor' : 'classic', 'words' => str_word_count($txt),
            'h1' => $count('h1'), 'h2' => $count('h2'), 'h3' => $count('h3'), 'headings' => array_slice($h, 0, 60),
            'images' => $acc['images'], 'images_no_alt' => $acc['images_no_alt'], 'schema' => $acc['schema'],
            'risky_claims' => array_values(array_unique(array_map('strtolower', $cl[0]))), 'modified' => $p->post_modified_gmt];
    }
}
SAB::init();
