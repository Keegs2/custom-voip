/*
 * mod_bab_audio: Build-a-Bot's audio leg between one call and its conversation helper
 * (docs/BUILD_A_BOT_ENGINE.md). Written for this image; it links only against FreeSWITCH's
 * core library and the C library.
 *
 * Ported from the Granite IVR engine's audio module (mod_granite_audio.c). Changes from it:
 * the names (bab_audio, the global variable bab_dir), the call audio rates it accepts
 * (32 and 48 kHz too, so a softphone leg on Opus can run a test bot), and the module sets the
 * global variable bab_enabled to "true" while it is loaded (contract B9: the API reads it).
 *
 * What it does: while it is started on a call, every frame the caller sends is copied (never
 * changed) to a local helper process, and audio the helper sends back replaces what the call
 * script would otherwise write to the caller (the silence `session:sleep` writes). The helper,
 * never FreeSWITCH, talks to the live voice service: no address, token or instruction text
 * ever enters this module, a channel variable, an event or a log line.
 *
 * What it cannot do: open a network connection. Its only socket is one AF_UNIX SOCK_SEQPACKET
 * connection to a path directly under the directory in the global variable `bab_dir` (the
 * entrypoint sets it to the tmpfs it checked). It never writes audio to a file and never logs it.
 *
 *   bab_audio <uuid> start <socket path> [<up rate> <down rate>]
 *   bab_audio <uuid> stop
 *
 * The socket carries whole messages (SOCK_SEQPACKET: the kernel keeps the boundaries, so there is
 * no stream parser here). Byte 0 is the type, the rest the payload; integers are little-endian.
 *
 *   to the helper    'a' caller audio, 16-bit mono PCM at the up rate, one message per frame
 *                    'p' playback started          'e' playback ran empty
 *                    'c' cleared, u32 milliseconds dropped
 *                    's' once a second: u32 queued ms, u32 caller frames dropped (socket full),
 *                        u32 ms of helper audio dropped (queue full), u32 frames played
 *   from the helper  'A' audio to play, 16-bit mono PCM at the down rate (at most 32 KiB)
 *                    'C' clear the playback queue now (the caller started speaking)
 *                    'W' wake the call script (it is in session:sleep; sets the channel's break)
 *
 * Resampling runs here, in FreeSWITCH's own resampler (the Speex resampler the core already
 * links), on the call's media thread: the call's rate up or down to the up rate, the down rate
 * to the call's rate. Playback is paced by the call's own media clock, not by the helper: the
 * helper may send a whole sentence at once and stall afterwards without the caller hearing a gap.
 *
 * Both callbacks run on the call's own thread, under the core's media-bug lock; the socket is
 * non-blocking, so nothing here can hold the media thread. A helper that stops reading costs
 * dropped caller frames (counted), never a blocked call. Every buffer is bounded. Everything a
 * start allocates outside the session's pool (socket, resamplers, queue) is released by the
 * media bug's CLOSE callback, which the core runs on `stop`, on hangup and on module unload.
 */
#include <switch.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>

SWITCH_MODULE_LOAD_FUNCTION(mod_bab_audio_load);
SWITCH_MODULE_SHUTDOWN_FUNCTION(mod_bab_audio_shutdown);
SWITCH_MODULE_DEFINITION(mod_bab_audio, mod_bab_audio_load, mod_bab_audio_shutdown, NULL);

#define BA_PRIVATE "bab_audio"
#define BA_BUG "bab_audio"
#define BA_DIR_VARIABLE "bab_dir"
#define BA_ENABLED_VARIABLE "bab_enabled"
/* The largest message taken from the helper: a type byte and 32 KiB of audio. */
#define BA_MAX_PAYLOAD 32768
/* Work taken from the helper per frame, so a burst cannot hold the media thread: at most this
 * many messages and this much audio (64 KiB is 1.4 s at 24 kHz; the rest waits in the socket
 * for the next frame). */
#define BA_MAX_MESSAGES_PER_FRAME 8
#define BA_MAX_AUDIO_BYTES_PER_FRAME 65536
/* The most caller audio sent in one message: 120 ms at 24 kHz. */
#define BA_MAX_UP_SAMPLES 2880
/* The playback queue's limit: 180 s at the call's rate. More than that is dropped and counted. */
#define BA_QUEUE_SECONDS 180
#define BA_STATS_EVERY_FRAMES 50

typedef struct {
	int fd;
	uint32_t call_rate;
	uint32_t up_rate;
	uint32_t down_rate;
	switch_audio_resampler_t *up;
	switch_audio_resampler_t *down;
	switch_buffer_t *queue;
	switch_size_t queue_limit;
	switch_bool_t playing;
	switch_bool_t peer_gone;
	switch_bool_t gone_woken;
	uint32_t tx_dropped;
	uint32_t overflow_ms;
	uint32_t frames_played;
	uint32_t frames;
	switch_media_bug_t *bug;
	/* int16_t so the audio in it is aligned for the resampler; received into as bytes. */
	int16_t rx[BA_MAX_PAYLOAD / sizeof(int16_t) + 2];
	uint8_t tx[1 + BA_MAX_UP_SAMPLES * sizeof(int16_t)];
} ba_context_t;

static void put_u32(uint8_t *out, uint32_t value)
{
	out[0] = (uint8_t) (value & 0xff);
	out[1] = (uint8_t) ((value >> 8) & 0xff);
	out[2] = (uint8_t) ((value >> 16) & 0xff);
	out[3] = (uint8_t) ((value >> 24) & 0xff);
}

/* One whole message or nothing: a SOCK_SEQPACKET send never writes part of a message. */
static switch_bool_t ba_send(ba_context_t *ba, const uint8_t *message, size_t length)
{
	if (ba->fd < 0 || ba->peer_gone) {
		return SWITCH_FALSE;
	}
	if (send(ba->fd, message, length, MSG_DONTWAIT | MSG_NOSIGNAL) == (ssize_t) length) {
		return SWITCH_TRUE;
	}
	if (errno != EAGAIN && errno != EWOULDBLOCK && errno != ENOBUFS && errno != EINTR) {
		ba->peer_gone = SWITCH_TRUE;
	}
	return SWITCH_FALSE;
}

static void ba_send_type(ba_context_t *ba, char type)
{
	uint8_t message[1];
	message[0] = (uint8_t) type;
	ba_send(ba, message, sizeof(message));
}

static uint32_t ba_queue_ms(ba_context_t *ba)
{
	return (uint32_t) (switch_buffer_inuse(ba->queue) / sizeof(int16_t) * 1000 / ba->call_rate);
}

/* The caller's frame, copied to the helper at the up rate. The frame itself is not touched. */
static void ba_caller_frame(ba_context_t *ba, switch_frame_t *frame)
{
	const int16_t *samples;
	uint32_t count;

	if (!frame || !frame->data || frame->datalen < sizeof(int16_t) || ba->peer_gone
		|| switch_test_flag(frame, SFF_CNG)) {
		return;
	}
	samples = (const int16_t *) frame->data;
	count = frame->datalen / sizeof(int16_t);
	if (ba->up) {
		switch_resample_process(ba->up, (int16_t *) frame->data, count);
		samples = ba->up->to;
		count = ba->up->to_len;
	}
	if (count == 0) {
		return;
	}
	if (count > BA_MAX_UP_SAMPLES) {
		count = BA_MAX_UP_SAMPLES;
	}
	ba->tx[0] = 'a';
	memcpy(ba->tx + 1, samples, count * sizeof(int16_t));
	if (!ba_send(ba, ba->tx, 1 + count * sizeof(int16_t))) {
		ba->tx_dropped++;
	}
}

static void ba_queue_audio(ba_context_t *ba, int16_t *payload, uint32_t count)
{
	const int16_t *samples = payload;
	switch_size_t bytes;

	if (count == 0) {
		return;
	}
	if (ba->down) {
		switch_resample_process(ba->down, payload, count);
		samples = ba->down->to;
		count = ba->down->to_len;
	}
	bytes = (switch_size_t) count * sizeof(int16_t);
	if (switch_buffer_inuse(ba->queue) + bytes > ba->queue_limit) {
		ba->overflow_ms += count * 1000 / ba->call_rate;
		return;
	}
	switch_buffer_write(ba->queue, samples, bytes);
}

/* Everything the helper has sent, up to a few messages a frame. */
static void ba_read_helper(ba_context_t *ba, switch_core_session_t *session)
{
	int handled;
	size_t audio_bytes = 0;

	for (handled = 0; handled < BA_MAX_MESSAGES_PER_FRAME && audio_bytes < BA_MAX_AUDIO_BYTES_PER_FRAME
		 && !ba->peer_gone; handled++) {
		uint8_t *message = (uint8_t *) ba->rx;
		ssize_t length = recv(ba->fd, message, sizeof(ba->rx), MSG_DONTWAIT);

		if (length < 0) {
			if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
				ba->peer_gone = SWITCH_TRUE;
			}
			break;
		}
		if (length == 0) {
			ba->peer_gone = SWITCH_TRUE;
			break;
		}
		if ((size_t) length > 1 + BA_MAX_PAYLOAD) {
			/* Longer than the protocol allows (the kernel cut it at the buffer): ignored. */
			continue;
		}
		switch (message[0]) {
		case 'A':
			/* The audio starts at an odd address: move it down one byte, onto the int16_t array. */
			audio_bytes += (size_t) length - 1;
			memmove(message, message + 1, (size_t) length - 1);
			ba_queue_audio(ba, ba->rx, (uint32_t) (((size_t) length - 1) / sizeof(int16_t)));
			break;
		case 'C':
			{
				uint8_t reply[5];
				reply[0] = 'c';
				put_u32(reply + 1, ba_queue_ms(ba));
				switch_buffer_zero(ba->queue);
				ba->playing = SWITCH_FALSE;
				ba_send(ba, reply, sizeof(reply));
			}
			break;
		case 'W':
			switch_channel_set_flag(switch_core_session_get_channel(session), CF_BREAK);
			break;
		default:
			break;
		}
	}
}

/* The helper went away (seen reading or sending): wake the call script, once; it decides. */
static void ba_wake_if_gone(ba_context_t *ba, switch_core_session_t *session)
{
	if (ba->peer_gone && !ba->gone_woken) {
		ba->gone_woken = SWITCH_TRUE;
		switch_channel_set_flag(switch_core_session_get_channel(session), CF_BREAK);
	}
}

/* The frame about to go to the caller: the helper's audio when there is some, else as it was. */
static void ba_play_frame(ba_context_t *ba, switch_frame_t *frame)
{
	switch_size_t have, want;

	if (!frame || !frame->data || frame->datalen < sizeof(int16_t) || frame->datalen > frame->buflen
		|| switch_test_flag(frame, SFF_CNG)) {
		return;
	}
	want = frame->datalen & ~(switch_size_t) 1;
	have = switch_buffer_inuse(ba->queue);
	if (have == 0) {
		if (ba->playing) {
			ba->playing = SWITCH_FALSE;
			ba_send_type(ba, 'e');
		}
		return;
	}
	if (have < want) {
		memset(frame->data, 0, frame->datalen);
		want = have;
	}
	switch_buffer_read(ba->queue, frame->data, want);
	ba->frames_played++;
	if (!ba->playing) {
		ba->playing = SWITCH_TRUE;
		ba_send_type(ba, 'p');
	}
}

static void ba_stats(ba_context_t *ba)
{
	uint8_t message[17];

	message[0] = 's';
	put_u32(message + 1, ba_queue_ms(ba));
	put_u32(message + 5, ba->tx_dropped);
	put_u32(message + 9, ba->overflow_ms);
	put_u32(message + 13, ba->frames_played);
	ba_send(ba, message, sizeof(message));
}

/* Idempotent: every field it frees is set to its empty value. */
static void ba_release(ba_context_t *ba)
{
	if (ba->fd >= 0) {
		close(ba->fd);
		ba->fd = -1;
	}
	if (ba->up) {
		switch_resample_destroy(&ba->up);
	}
	if (ba->down) {
		switch_resample_destroy(&ba->down);
	}
	if (ba->queue) {
		switch_buffer_destroy(&ba->queue);
	}
}

static switch_bool_t ba_callback(switch_media_bug_t *bug, void *user_data, switch_abc_type_t type)
{
	ba_context_t *ba = (ba_context_t *) user_data;
	switch_core_session_t *session = switch_core_media_bug_get_session(bug);
	switch_frame_t *frame;

	switch (type) {
	case SWITCH_ABC_TYPE_READ_REPLACE:
		frame = switch_core_media_bug_get_read_replace_frame(bug);
		ba_caller_frame(ba, frame);
		switch_core_media_bug_set_read_replace_frame(bug, frame);
		break;
	case SWITCH_ABC_TYPE_WRITE_REPLACE:
		frame = switch_core_media_bug_get_write_replace_frame(bug);
		if (ba->fd >= 0 && !ba->peer_gone) {
			ba_read_helper(ba, session);
		}
		ba_wake_if_gone(ba, session);
		ba_play_frame(ba, frame);
		switch_core_media_bug_set_write_replace_frame(bug, frame);
		if (++ba->frames % BA_STATS_EVERY_FRAMES == 0) {
			ba_stats(ba);
		}
		break;
	case SWITCH_ABC_TYPE_CLOSE:
		/* A wake that came in the conversation's last frame must not cut the next sleep short. */
		switch_channel_clear_flag(switch_core_session_get_channel(session), CF_BREAK);
		switch_channel_set_private(switch_core_session_get_channel(session), BA_PRIVATE, NULL);
		ba->bug = NULL;
		ba_release(ba);
		break;
	default:
		break;
	}
	return SWITCH_TRUE;
}

/* The rates the helper speaks. */
static switch_bool_t ba_rate_allowed(uint32_t rate)
{
	return rate == 8000 || rate == 16000 || rate == 24000;
}

/* The rates a call's audio may have: the helper's, plus wideband softphone legs (Opus). */
static switch_bool_t ba_call_rate_allowed(uint32_t rate)
{
	return ba_rate_allowed(rate) || rate == 32000 || rate == 48000;
}

/* The socket must be a plain path directly under the directory the entrypoint named: no "..",
 * no other place, no subdirectory. */
static switch_bool_t ba_path_allowed(const char *path)
{
	const char *dir = switch_core_get_variable(BA_DIR_VARIABLE);
	size_t dir_length;

	if (zstr(dir) || zstr(path) || dir[0] != '/') {
		return SWITCH_FALSE;
	}
	dir_length = strlen(dir);
	if (strlen(path) >= sizeof(((struct sockaddr_un *) 0)->sun_path) || strstr(path, "..")) {
		return SWITCH_FALSE;
	}
	return strncmp(path, dir, dir_length) == 0 && path[dir_length] == '/' && path[dir_length + 1] != '\0'
		&& !strchr(path + dir_length + 1, '/');
}

static const char *ba_start(switch_core_session_t *session, const char *path, uint32_t up_rate, uint32_t down_rate)
{
	switch_channel_t *channel = switch_core_session_get_channel(session);
	switch_codec_implementation_t read_impl = { 0 };
	struct sockaddr_un address;
	ba_context_t *ba;
	int flags;

	if (switch_channel_get_private(channel, BA_PRIVATE)) {
		return "already started";
	}
	if (!ba_path_allowed(path)) {
		return "socket path not allowed";
	}
	if (!ba_rate_allowed(up_rate) || !ba_rate_allowed(down_rate)) {
		return "rate not allowed";
	}
	if (!switch_channel_media_ready(channel)) {
		return "no media";
	}
	switch_core_session_get_read_impl(session, &read_impl);
	if (read_impl.number_of_channels != 1 || !ba_call_rate_allowed(read_impl.actual_samples_per_second)) {
		return "call audio is not mono at 8, 16, 24, 32 or 48 kHz";
	}

	/* From the session's pool (zeroed; freed with the session). Sockets, resamplers and the
	 * queue are released by ba_release, on every exit path below and on CLOSE. */
	ba = switch_core_session_alloc(session, sizeof(*ba));
	ba->fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
	if (ba->fd < 0) {
		return "socket failed";
	}
	memset(&address, 0, sizeof(address));
	address.sun_family = AF_UNIX;
	switch_copy_string(address.sun_path, path, sizeof(address.sun_path));
	/* A local connect either succeeds at once or fails at once (ECONNREFUSED, ENOENT, EAGAIN). */
	flags = fcntl(ba->fd, F_GETFL, 0);
	if (flags < 0 || fcntl(ba->fd, F_SETFL, flags | O_NONBLOCK) < 0
		|| connect(ba->fd, (struct sockaddr *) &address, sizeof(address)) < 0) {
		ba_release(ba);
		return "connect failed";
	}

	ba->call_rate = read_impl.actual_samples_per_second;
	ba->up_rate = up_rate;
	ba->down_rate = down_rate;
	ba->queue_limit = (switch_size_t) ba->call_rate * sizeof(int16_t) * BA_QUEUE_SECONDS;
	if (switch_buffer_create_dynamic(&ba->queue, 8192, 8192, 0) != SWITCH_STATUS_SUCCESS) {
		ba_release(ba);
		return "no memory";
	}
	if (up_rate != ba->call_rate
		&& switch_resample_create(&ba->up, ba->call_rate, up_rate, BA_MAX_UP_SAMPLES * sizeof(int16_t),
								  SWITCH_RESAMPLE_QUALITY, 1) != SWITCH_STATUS_SUCCESS) {
		ba_release(ba);
		return "resampler failed";
	}
	if (down_rate != ba->call_rate
		&& switch_resample_create(&ba->down, down_rate, ba->call_rate, BA_MAX_PAYLOAD, SWITCH_RESAMPLE_QUALITY,
								  1) != SWITCH_STATUS_SUCCESS) {
		ba_release(ba);
		return "resampler failed";
	}
	if (switch_core_media_bug_add(session, BA_BUG, NULL, ba_callback, ba, 0,
								  SMBF_READ_REPLACE | SMBF_WRITE_REPLACE | SMBF_NO_PAUSE, &ba->bug) != SWITCH_STATUS_SUCCESS) {
		ba->bug = NULL;
		ba_release(ba);
		return "media bug refused";
	}
	switch_channel_set_private(channel, BA_PRIVATE, ba);
	return NULL;
}

#define BA_SYNTAX "<uuid> start <socket path> [<up rate> <down rate>] | <uuid> stop"
SWITCH_STANDARD_API(bab_audio_function)
{
	char *copy = NULL, *argv[5] = { 0 };
	int argc;
	switch_core_session_t *target;
	const char *problem = NULL;

	(void) session;
	if (zstr(cmd) || !(copy = strdup(cmd))) {
		stream->write_function(stream, "-USAGE: %s\n", BA_SYNTAX);
		return SWITCH_STATUS_SUCCESS;
	}
	argc = switch_separate_string(copy, ' ', argv, (sizeof(argv) / sizeof(argv[0])));
	if (argc < 2 || !(target = switch_core_session_locate(argv[0]))) {
		stream->write_function(stream, argc < 2 ? "-USAGE: %s\n" : "-ERR no such call\n", BA_SYNTAX);
		free(copy);
		return SWITCH_STATUS_SUCCESS;
	}
	if (!strcmp(argv[1], "start") && (argc == 3 || argc == 5)) {
		uint32_t up_rate = argc == 5 ? (uint32_t) atoi(argv[3]) : 16000;
		uint32_t down_rate = argc == 5 ? (uint32_t) atoi(argv[4]) : 24000;
		problem = ba_start(target, argv[2], up_rate, down_rate);
	} else if (!strcmp(argv[1], "stop") && argc == 2) {
		ba_context_t *ba = switch_channel_get_private(switch_core_session_get_channel(target), BA_PRIVATE);
		if (ba && ba->bug) {
			switch_media_bug_t *bug = ba->bug;
			switch_core_media_bug_remove(target, &bug);
		} else {
			problem = "not started";
		}
	} else {
		problem = "usage";
	}
	if (problem) {
		/* The reason only: never the path's contents beyond what the caller of the API gave. */
		switch_log_printf(SWITCH_CHANNEL_SESSION_LOG(target), SWITCH_LOG_WARNING, "bab_audio %s: %s\n", argv[1],
						  problem);
		stream->write_function(stream, "-ERR %s\n", problem);
	} else {
		stream->write_function(stream, "+OK\n");
	}
	switch_core_session_rwunlock(target);
	free(copy);
	return SWITCH_STATUS_SUCCESS;
}

SWITCH_MODULE_LOAD_FUNCTION(mod_bab_audio_load)
{
	switch_api_interface_t *api_interface;
	const char *dir = switch_core_get_variable(BA_DIR_VARIABLE);

	/* The entrypoint writes the bab_dir global and the load line together, only after it has
	 * checked the settings and the tmpfs. A load without the directory is refused. */
	if (zstr(dir) || dir[0] != '/') {
		switch_log_printf(SWITCH_CHANNEL_LOG, SWITCH_LOG_ERROR,
						  "mod_bab_audio: the bab_dir global is not set; not loading (Build-a-Bot stays off)\n");
		switch_core_set_variable(BA_ENABLED_VARIABLE, "false");
		return SWITCH_STATUS_FALSE;
	}

	*module_interface = switch_loadable_module_create_module_interface(pool, modname);
	SWITCH_ADD_API(api_interface, "bab_audio", "Build-a-Bot: a call's audio to and from its conversation helper",
				   bab_audio_function, BA_SYNTAX);
	/* Contract B9: true only while the audio module is loaded. */
	switch_core_set_variable(BA_ENABLED_VARIABLE, "true");
	return SWITCH_STATUS_SUCCESS;
}

SWITCH_MODULE_SHUTDOWN_FUNCTION(mod_bab_audio_shutdown)
{
	switch_core_set_variable(BA_ENABLED_VARIABLE, "false");
	return SWITCH_STATUS_SUCCESS;
}
