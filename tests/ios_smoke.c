// SPDX-License-Identifier: LGPL-2.1-or-later
//
// Run in the iOS Simulator by ios_simulator.sh: checks that this libmpv has the
// outputs an iOS host relies on (vo_avfoundation, ao_avfoundation, ao_spatial)
// and was built with GPL features off, then plays each file given with null
// outputs and fails unless every one reaches its end.

#include <stdio.h>
#include <string.h>

#include <Mpv/client.h>

static int fail(const char *what, const char *detail) {
    fprintf(stderr, "FAIL %s: %s\n", what, detail);
    return 1;
}

static int play(const char *path) {
    mpv_handle *mpv = mpv_create();
    if (!mpv)
        return fail("mpv_create", path);
    mpv_set_option_string(mpv, "config", "no");
    mpv_set_option_string(mpv, "vo", "null");
    mpv_set_option_string(mpv, "ao", "null");
    if (mpv_initialize(mpv) < 0)
        return fail("mpv_initialize", path);
    const char *load[] = {"loadfile", path, NULL};
    mpv_command(mpv, load);
    int result = 1;
    for (;;) {
        mpv_event *event = mpv_wait_event(mpv, 20);
        if (event->event_id == MPV_EVENT_NONE) {
            fail("timed out", path);
            break;
        }
        if (event->event_id == MPV_EVENT_END_FILE) {
            mpv_event_end_file *end = event->data;
            if (end->reason == MPV_END_FILE_REASON_EOF)
                result = 0;
            else
                fail(mpv_error_string(end->error), path);
            break;
        }
    }
    printf("%s %s\n", result ? "FAIL" : "ok", path);
    mpv_terminate_destroy(mpv);
    return result;
}

int main(int argc, char **argv) {
    mpv_handle *mpv = mpv_create();
    if (!mpv || mpv_initialize(mpv) < 0)
        return fail("mpv", "initialize");
    int failed = 0;
    // Setting an output by name fails if no output has that name.
    const char *outputs[][2] = {{"vo", "avfoundation"}, {"ao", "avfoundation"}, {"ao", "spatial"}};
    for (size_t i = 0; i < sizeof(outputs) / sizeof(outputs[0]); i++) {
        if (mpv_set_option_string(mpv, outputs[i][0], outputs[i][1]) < 0)
            failed |= fail(outputs[i][0], outputs[i][1]);
    }
    char *configuration = mpv_get_property_string(mpv, "mpv-configuration");
    if (!configuration || !strstr(configuration, "-Dgpl=false"))
        failed |= fail("license", "not built with -Dgpl=false");
    mpv_free(configuration);
    char *version = mpv_get_property_string(mpv, "mpv-version");
    char *ffmpeg = mpv_get_property_string(mpv, "ffmpeg-version");
    printf("%s, FFmpeg %s\n", version, ffmpeg);
    mpv_free(version);
    mpv_free(ffmpeg);
    mpv_terminate_destroy(mpv);

    for (int i = 1; i < argc; i++)
        failed |= play(argv[i]);
    return failed;
}
