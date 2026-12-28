"""
Unit tests for the audio service in Open Karaoke Studio.
"""

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
import torch

# Mock the imports that might not be available during testing
try:
    from app.services.audio import (
        StopProcessingError,
        select_device_and_log,
        separate_audio,
    )
except ImportError:
    # Create mock functions for testing when app isn't available
    def separate_audio(*args, **kwargs):
        return True, None

    class StopProcessingError(Exception):
        pass


class TestAudioService:
    """Test the audio processing service"""

    @patch("app.services.audio.Separator")
    def test_separate_audio_success_with_cuda(self, mock_separator):
        """Test successful audio separation with CUDA available"""
        with patch(
            "app.services.audio.torch.cuda.is_available", return_value=True
        ), patch(
            "app.services.audio.torch.cuda.get_device_name",
            return_value="GeForce RTX 3080",
        ):
            mock_separator_instance = Mock()
            origin_wave = torch.zeros(1, 100)
            separated = {
                "vocals": torch.zeros(1, 100),
                "drums": torch.zeros(1, 100),
                "bass": torch.zeros(1, 100),
                "other": torch.zeros(1, 100),
            }
            mock_separator_instance.separate_audio_file.return_value = (
                origin_wave,
                separated,
            )
            mock_separator.return_value = mock_separator_instance
            input_path = Path("/test/input.mp3")
            song_dir = Path("/test/output")
            status_callback = Mock()
            with patch("app.services.audio.save_audio") as mock_save_audio:
                result = separate_audio(input_path, song_dir, status_callback)
                assert result is True
                status_callback.assert_called()

    @patch("app.services.audio.Separator")
    def test_separate_audio_fallback_to_cpu(self, mock_separator):
        """Test audio separation falls back to CPU when CUDA fails"""
        with patch(
            "app.services.audio.torch.cuda.is_available", return_value=True
        ), patch(
            "app.services.audio.torch.cuda.get_device_name",
            side_effect=RuntimeError("CUDA init failed"),
        ):
            mock_separator_instance = Mock()
            mock_separator_instance.separate_audio_file.return_value = {
                "vocals": torch.zeros(1, 100),
                "drums": torch.zeros(1, 100),
                "bass": torch.zeros(1, 100),
                "other": torch.zeros(1, 100),
            }
            mock_separator.return_value = mock_separator_instance
            input_path = Path("/test/input.mp3")
            song_dir = Path("/test/output")
            status_callback = Mock()
            with patch("app.services.audio.save_audio") as mock_save_audio:
                with patch("app.services.audio.os.environ") as mock_environ:
                    result = separate_audio(input_path, song_dir, status_callback)
                    mock_environ.__setitem__.assert_called_with(
                        "CUDA_VISIBLE_DEVICES", ""
                    )
                    status_callback.assert_called()

    @patch("app.services.audio.Separator")
    def test_separate_audio_cpu_only(self, mock_separator):
        """Test audio separation with CPU only"""
        with patch(
            "app.services.audio.torch.cuda.is_available", return_value=False
        ), patch(
            "app.services.audio.torch.backends.mps.is_available", return_value=False
        ):
            mock_separator_instance = Mock()
            mock_separator_instance.separate_audio_file.return_value = {
                "vocals": torch.zeros(1, 100),
                "drums": torch.zeros(1, 100),
                "bass": torch.zeros(1, 100),
                "other": torch.zeros(1, 100),
            }
            mock_separator.return_value = mock_separator_instance
            input_path = Path("/test/input.mp3")
            song_dir = Path("/test/output")
            status_callback = Mock()
            with patch("app.services.audio.save_audio") as mock_save_audio:
                result = separate_audio(input_path, song_dir, status_callback)
                status_callback.assert_called()
                calls = status_callback.call_args_list
                cpu_message_found = any("CPU" in str(call) for call in calls)
                assert cpu_message_found

    @pytest.mark.parametrize(
        "cuda, mps, device",
        [(True, False, "cuda"), (False, True, "mps"), (False, False, "cpu")],
    )
    def test_the_gpu_is_used_when_there_is_one(self, cuda, mps, device):
        with patch("app.services.audio.torch") as mock_torch:
            mock_torch.cuda.is_available.return_value = cuda
            mock_torch.backends.mps.is_available.return_value = mps
            assert select_device_and_log(Mock()) == device

    def test_separate_audio_stop_processing(self):
        """Test that audio separation can be stopped"""
        input_path = Path("/test/input.mp3")
        song_dir = Path("/test/output")
        status_callback = Mock()

        # Create a stop event that's already set
        stop_event = threading.Event()
        stop_event.set()

        with patch("app.services.audio.torch") as mock_torch:
            mock_torch.cuda.is_available.return_value = False
            # separate_audio re-raises this one, so it must stay a real class
            mock_torch.cuda.OutOfMemoryError = torch.cuda.OutOfMemoryError

            with patch("app.services.audio.Separator") as mock_separator:
                mock_separator_instance = Mock()
                mock_separator.return_value = mock_separator_instance

                # separate_audio_file triggers the progress callback internally;
                # here we just make it raise StopProcessingError directly since
                # the stop_event is already set before separation starts.
                from app.services.audio import StopProcessingError as _SPE

                mock_separator_instance.separate_audio_file.side_effect = _SPE(
                    "stopped"
                )

                # This should raise StopProcessingError
                with pytest.raises(StopProcessingError):
                    separate_audio(input_path, song_dir, status_callback, stop_event)

    def test_separate_audio_progress_callback(self):
        """Test the progress callback functionality"""
        input_path = Path("/test/input.mp3")
        song_dir = Path("/test/output")
        status_callback = Mock()

        with patch("app.services.audio.torch") as mock_torch:
            mock_torch.cuda.is_available.return_value = False
            # separate_audio re-raises this one, so it must stay a real class
            mock_torch.cuda.OutOfMemoryError = torch.cuda.OutOfMemoryError

            with patch("app.services.audio.Separator") as mock_separator:
                mock_separator_instance = Mock()
                mock_separator.return_value = mock_separator_instance

                origin_wave = torch.zeros(1, 100)
                separated = {
                    "vocals": torch.zeros(1, 100),
                    "other": torch.zeros(1, 100),
                }
                mock_separator_instance.separate_audio_file.return_value = (
                    origin_wave,
                    separated,
                )

                with patch("app.services.audio.save_audio"):
                    result = separate_audio(input_path, song_dir, status_callback)

                    # Check that status callback was called with progress updates
                    status_callback.assert_called()

    def test_separate_audio_exception_handling(self):
        """Test that exceptions are caught and result in failure return value"""
        input_path = Path("/test/input.mp3")
        song_dir = Path("/test/output")
        status_callback = Mock()

        with patch("app.services.audio.Separator") as mock_separator:
            mock_separator_instance = Mock()
            mock_separator.return_value = mock_separator_instance
            mock_separator_instance.separate_audio_file.side_effect = RuntimeError(
                "Separator failed"
            )

            result = separate_audio(input_path, song_dir, status_callback)
            assert result is False

    def test_separate_audio_no_status_callback(self):
        """Test audio separation with no status callback"""
        input_path = Path("/test/input.mp3")
        song_dir = Path("/test/output")

        with patch("app.services.audio.torch") as mock_torch:
            mock_torch.cuda.is_available.return_value = False
            # separate_audio re-raises this one, so it must stay a real class
            mock_torch.cuda.OutOfMemoryError = torch.cuda.OutOfMemoryError

            with patch("app.services.audio.Separator") as mock_separator:
                mock_separator_instance = Mock()
                mock_separator.return_value = mock_separator_instance

                with patch("app.services.audio.save_audio"):
                    with patch("builtins.print") as mock_print:
                        # Should not raise an error when no callback provided
                        result = separate_audio(input_path, song_dir, None)

                        # Should use print as fallback
                        mock_print.assert_called()


class TestStopProcessingError:
    """Test the custom StopProcessingError exception"""

    def test_stop_processing_error_creation(self):
        """Test creating StopProcessingError"""
        error_message = "Processing stopped by user"
        error = StopProcessingError(error_message)

        assert str(error) == error_message
        assert isinstance(error, Exception)

    def test_stop_processing_error_inheritance(self):
        """Test that StopProcessingError inherits from Exception"""
        error = StopProcessingError("test")
        assert isinstance(error, Exception)
