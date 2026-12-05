// SPDX-License-Identifier: LGPL-2.1-or-later
#include <stddef.h>

#include <libavcodec/jni.h>
#include <mpv/client.h>

// A host using dlopen cannot call FFmpeg's JNI entry point by library name
// when FFmpeg is linked into libmpv.
MPV_EXPORT int mpv_lavc_set_java_vm(void *vm)
{
    return av_jni_set_java_vm(vm, NULL);
}
