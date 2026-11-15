import sys


if __name__ == "__main__":
    # Frozen decoder subprocess must avoid importing Qt/OpenCV and their FFmpeg.
    if sys.argv[1:] == ['--decoder-worker']:
        from noise_detect.camera.av_decoder import main
    elif sys.argv[1:2] == ['--dac-worker'] and len(sys.argv) in (2, 4):
        from noise_detect.dac.worker import main
    else:
        from noise_detect.app import main
    raise SystemExit(main())
