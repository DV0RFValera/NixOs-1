#language slang 2026
import kitty_custom_shader_types;

// Text-first effects. MODE: 0 open, 1 copy, 2 paste,
// 3 typing, 4 command-finish, 5 bell.
static const float MODE = 0.0;
static const float3 RED = float3(0.69, 0.07, 0.07);
static const float3 BRIGHT = float3(1.0, 0.16, 0.16);

float hash21(float2 p) {
    float h = sin(dot(p, float2(127.1, 311.7))) * 43758.5453;
    return h - floor(h);
}

public float4 fragment_main(float4 color, KittyTextures t,
                            KittyCustomShaderData d) {
    float p = clamp(t.animation_progress, 0.0, 1.0);
    float fade = 1.0 - p;
    float2 pos = t.pos;
    float3 rgb = color.rgb;
    // glyph mask: bright pixels are text, dark pixels are background
    float lum = max(rgb.r, max(rgb.g, rgb.b));
    float glyph = smoothstep(0.06, 0.35, lum);

    if (MODE < 0.5) {
        // open: characters pop in cell by cell, top rows first,
        // with a red glitch flash as each cell lands
        float2 cell = floor(pos * float2(140.0, 44.0));
        float rnd = hash21(cell);
        float threshold = (1.0 - pos.y) * 0.65 + rnd * 0.35;
        float landed = step(threshold, p);
        float just = smoothstep(0.10, 0.0, abs(p - threshold));
        rgb *= lerp(0.12, 1.0, landed);
        rgb += BRIGHT * glyph * just;
        float split = just * 0.003;
        rgb.r = max(rgb.r, t.backbuffer.Sample(pos + float2(split, 0.0)).r * just);
    } else if (MODE < 1.5) {
        // copy: ring sweeps out, glyphs it crosses flash red
        float2 c = float2(0.5, 0.5);
        if (d.cursor_trail_edge.y > d.cursor_trail_edge.x) {
            c = float2((d.cursor_trail_edge.x + d.cursor_trail_edge.y) * 0.5,
                       (d.cursor_trail_edge.z + d.cursor_trail_edge.w) * 0.5);
        } else if (d.mouse_pos.x >= 0.0 && d.mouse_pos.x <= 1.0
                   && d.mouse_pos.y >= 0.0 && d.mouse_pos.y <= 1.0) {
            c = d.mouse_pos.xy;
        }
        float aspect = float(d.viewport_size_pixels.x)
                     / max(float(d.viewport_size_pixels.y), 1.0);
        float dist = length((pos - c) * float2(aspect, 1.0));
        float ring = smoothstep(0.05, 0.0, abs(dist - p * 1.1)) * fade;
        rgb = lerp(rgb, BRIGHT, glyph * ring * 0.85);
        rgb += RED * ring * 0.25;
    } else if (MODE < 2.5) {
        // paste: each line types itself in left to right,
        // fresh glyphs glow red then settle
        float row = floor(pos.y * 44.0);
        float row_delay = hash21(float2(row, 7.0)) * 0.25;
        float local = clamp((p - row_delay) / 0.75, 0.0, 1.0);
        float revealed = step(pos.x, local * 1.05);
        float fresh = smoothstep(0.08, 0.0, abs(pos.x - local * 1.05));
        rgb *= lerp(0.15, 1.0, revealed);
        rgb = lerp(rgb, BRIGHT, glyph * fresh * fade);
    } else if (MODE < 3.5) {
        // typing: glyphs near recent cursor positions glow and decay,
        // background untouched
        float glow = 0.0;
        for (int i = 0; i < 8; i++) {
            float age = d.cursor_trail_history_age[i / 4][i % 4];
            if (age < 0.0 || age > 0.6) continue;
            float4 to = d.cursor_trail_history_to[i];
            float2 c = float2((to.x + to.y) * 0.5, (to.z + to.w) * 0.5);
            float dist = length((pos - c) * float2(1.6, 1.0));
            glow = max(glow, smoothstep(0.06, 0.0, dist) * (1.0 - age / 0.6));
        }
        // glyphs near the cursor jitter sideways and flicker like
        // cipher while they cool down; text itself never changes
        float2 cell = floor(pos * float2(140.0, 44.0));
        float flick = hash21(cell + floor(d.timestamp * 18.0));
        float jitter = (flick - 0.5) * 0.014 * glow;
        float3 shifted = t.backbuffer.Sample(pos + float2(jitter, 0.0)).rgb;
        rgb = lerp(rgb, shifted, glyph * glow);
        rgb = lerp(rgb, BRIGHT, glyph * glow * (0.45 + 0.55 * flick));
        rgb += RED * glow * 0.18;
    } else if (MODE < 4.5) {
        // command finished: a highlight sweep runs across the text
        float sweep = smoothstep(0.10, 0.0, abs(pos.x - p * 1.2)) * fade;
        rgb = lerp(rgb, BRIGHT, glyph * sweep * 0.7);
    } else {
        // bell: glyphs shake in bands, background stays put
        float band = step(0.88, fract(pos.y * 30.0 + d.timestamp * 9.0));
        float shift = band * fade * fade * 0.012;
        float3 shifted = t.backbuffer.Sample(pos + float2(shift, 0.0)).rgb;
        rgb = lerp(rgb, shifted, glyph);
        rgb = lerp(rgb, BRIGHT, glyph * band * fade * 0.45);
    }
    if (MODE > 6.5) {
        // halo by bloom: cursor has unique color #ff0033 (blue > green),
        // sample around each pixel, glow where cursor pixels are near.
        // No trail position, so zero lag.
        float aspect = float(d.viewport_size_pixels.x)
                     / max(float(d.viewport_size_pixels.y), 1.0);
        float pulse = 0.75 + 0.25 * sin(d.timestamp * 4.0);
        float bloom = 0.0;
        for (int i = 0; i < 96; i++) {
            float fi = float(i);
            float ang = fi * 2.39996;
            float rad = 0.003 + 0.034 * sqrt(fi / 96.0);
            float2 off = float2(cos(ang) / aspect, sin(ang)) * rad;
            float3 s = t.backbuffer.Sample(pos + off).rgb;
            float mask = smoothstep(0.55, 0.95, s.r)
                       * smoothstep(0.008, 0.028, s.b - s.g);
            bloom += mask * exp(-rad * rad * 1900.0);
        }
        rgb += BRIGHT * bloom * pulse * 0.035;
        rgb += RED * bloom * pulse * 0.022;
        // red particles burst from the cursor on each typed char
        float4 e = float4(
            min(min(d.cursor_trail_corners_x.x, d.cursor_trail_corners_x.y),
                min(d.cursor_trail_corners_x.z, d.cursor_trail_corners_x.w)),
            max(max(d.cursor_trail_corners_x.x, d.cursor_trail_corners_x.y),
                max(d.cursor_trail_corners_x.z, d.cursor_trail_corners_x.w)),
            max(max(d.cursor_trail_corners_y.x, d.cursor_trail_corners_y.y),
                max(d.cursor_trail_corners_y.z, d.cursor_trail_corners_y.w)),
            min(min(d.cursor_trail_corners_y.x, d.cursor_trail_corners_y.y),
                min(d.cursor_trail_corners_y.z, d.cursor_trail_corners_y.w)));
        if (e.y > e.x) {
            float2 c = float2((e.x + e.y) * 0.5, (e.z + e.w) * 0.5);
            for (int m = 0; m < 4; m++) {
                float age = d.cursor_trail_history_age[m / 4][m % 4];
                if (age < 0.0 || age > 0.55) continue;
                for (int i = 0; i < 14; i++) {
                    float h1 = hash21(float2(float(i), float(m) * 17.0));
                    float h2 = hash21(float2(float(m) * 31.0, float(i)));
                    float ang = h1 * 6.28318;
                    float speed = 0.05 + h2 * 0.11;
                    float2 pp = c + float2(cos(ang) / aspect, sin(ang))
                              * speed * age;
                    pp.y -= age * age * 0.05;
                    float pd = length((pos - pp) * float2(aspect, 1.0));
                    float life = 1.0 - age / 0.55;
                    rgb += BRIGHT * exp(-pd * pd * 26000.0) * life * 0.9;
                }
            }
        }
    }
    return float4(rgb, color.a);
}
