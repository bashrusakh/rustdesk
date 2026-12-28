use std::sync::Arc;

use tokio::sync::{mpsc, oneshot, watch, Mutex};
pub use webrtc::{
    data_channel::{DataChannel, DataChannelEvent},
    peer_connection::RTCSessionDescription,
};
use webrtc::{
    error::{Error, Result},
    peer_connection::{
        PeerConnection, PeerConnectionBuilder, PeerConnectionEventHandler, RTCIceGatheringState,
    },
    runtime::default_runtime,
};

struct EventHandler {
    gather_complete: Mutex<Option<oneshot::Sender<()>>>,
    data_channels: mpsc::UnboundedSender<Arc<dyn DataChannel>>,
}

#[async_trait::async_trait]
impl PeerConnectionEventHandler for EventHandler {
    async fn on_ice_gathering_state_change(&self, state: RTCIceGatheringState) {
        if state != RTCIceGatheringState::Complete {
            return;
        }
        if let Some(tx) = self.gather_complete.lock().await.take() {
            let _ = tx.send(());
        }
    }

    async fn on_data_channel(&self, data_channel: Arc<dyn DataChannel>) {
        let _ = self.data_channels.send(data_channel);
    }
}

/// A native peer connection with complete-SDP offer/answer helpers.
///
/// Signaling, authentication, and session routing remain the caller's responsibility.
pub struct PeerTransport {
    connection: Arc<dyn PeerConnection>,
    gather_complete: Option<oneshot::Receiver<()>>,
    data_channels: Mutex<mpsc::UnboundedReceiver<Arc<dyn DataChannel>>>,
    close_signal: watch::Sender<bool>,
}

impl PeerTransport {
    /// Create a peer connection bound to the local interfaces.
    pub async fn new() -> Result<Self> {
        Self::new_with_udp_addr("0.0.0.0:0").await
    }

    async fn new_with_udp_addr(bind_addr: &str) -> Result<Self> {
        let runtime = default_runtime()
            .ok_or_else(|| Error::Other("WebRTC Tokio runtime is unavailable".to_owned()))?;
        let (gather_complete_tx, gather_complete) = oneshot::channel();
        let (data_channel_tx, data_channels) = mpsc::unbounded_channel();
        let (close_signal, _) = watch::channel(false);
        let handler = Arc::new(EventHandler {
            gather_complete: Mutex::new(Some(gather_complete_tx)),
            data_channels: data_channel_tx,
        });
        let connection = PeerConnectionBuilder::new()
            .with_runtime(runtime)
            .with_handler(handler)
            .with_udp_addrs(vec![bind_addr.to_owned()])
            .build()
            .await?;

        Ok(Self {
            connection: Arc::new(connection),
            gather_complete: Some(gather_complete),
            data_channels: Mutex::new(data_channels),
            close_signal,
        })
    }

    /// Create the local reliable DataChannel used by an offerer.
    pub async fn create_data_channel(&self, label: &str) -> Result<Arc<dyn DataChannel>> {
        self.connection.create_data_channel(label, None).await
    }

    /// Create an offer and wait for ICE gathering so its SDP is self-contained.
    pub async fn create_offer(&mut self) -> Result<RTCSessionDescription> {
        let offer = self.connection.create_offer(None).await?;
        self.connection.set_local_description(offer).await?;
        self.local_description_after_gathering().await
    }

    /// Apply a remote offer and create a complete-SDP answer.
    pub async fn accept_offer(
        &mut self,
        offer: RTCSessionDescription,
    ) -> Result<RTCSessionDescription> {
        self.connection.set_remote_description(offer).await?;
        let answer = self.connection.create_answer(None).await?;
        self.connection.set_local_description(answer).await?;
        self.local_description_after_gathering().await
    }

    /// Apply the answer to this peer's local offer.
    pub async fn accept_answer(&self, answer: RTCSessionDescription) -> Result<()> {
        self.connection.set_remote_description(answer).await
    }

    /// Wait for a DataChannel opened by the remote peer.
    pub async fn next_data_channel(&self) -> Result<Arc<dyn DataChannel>> {
        let mut close_signal = self.close_signal.subscribe();
        if *close_signal.borrow() {
            return Err(Error::Other(
                "peer connection closed before a DataChannel arrived".to_owned(),
            ));
        }

        let mut data_channels = self.data_channels.lock().await;
        tokio::select! {
            biased;
            _ = close_signal.changed() => Err(Error::Other(
                "peer connection closed before a DataChannel arrived".to_owned(),
            )),
            channel = data_channels.recv() => channel.ok_or_else(|| {
                Error::Other("peer connection closed before a DataChannel arrived".to_owned())
            }),
        }
    }

    /// Close this peer connection.
    pub async fn close(&self) -> Result<()> {
        self.close_signal.send_replace(true);
        self.connection.close().await
    }

    async fn local_description_after_gathering(&mut self) -> Result<RTCSessionDescription> {
        self.gather_complete
            .take()
            .ok_or_else(|| Error::Other("ICE gathering was already awaited".to_owned()))?
            .await
            .map_err(|_| Error::Other("ICE gathering ended before completion".to_owned()))?;
        self.connection
            .local_description()
            .await
            .ok_or_else(|| Error::Other("peer connection has no local description".to_owned()))
    }
}

#[cfg(test)]
mod tests {
    use std::{sync::Arc, time::Duration};

    use bytes::BytesMut;
    use tokio::time::timeout;

    use super::{DataChannel, DataChannelEvent, PeerTransport, Result};
    use webrtc::error::Error;

    async fn wait_until_open(channel: &Arc<dyn DataChannel>) -> Result<()> {
        loop {
            match channel.poll().await {
                Some(DataChannelEvent::OnOpen) => return Ok(()),
                Some(DataChannelEvent::OnClose) | None => {
                    return Err(Error::Other("DataChannel closed before opening".to_owned()));
                }
                _ => {}
            }
        }
    }

    async fn next_message(channel: &Arc<dyn DataChannel>) -> Result<Vec<u8>> {
        loop {
            match channel.poll().await {
                Some(DataChannelEvent::OnMessage(message)) => return Ok(message.data.to_vec()),
                Some(DataChannelEvent::OnClose) | None => {
                    return Err(Error::Other(
                        "DataChannel closed before receiving bytes".to_owned(),
                    ));
                }
                _ => {}
            }
        }
    }

    async fn wait_until_closed(channel: &Arc<dyn DataChannel>) -> Result<()> {
        loop {
            match channel.poll().await {
                Some(DataChannelEvent::OnClose) | None => return Ok(()),
                _ => {}
            }
        }
    }

    #[tokio::test]
    async fn peers_exchange_bytes_and_close() -> Result<()> {
        timeout(Duration::from_secs(20), async {
            let mut offerer = PeerTransport::new_with_udp_addr("127.0.0.1:0").await?;
            let mut answerer = PeerTransport::new_with_udp_addr("127.0.0.1:0").await?;

            let result: Result<()> = async {
                let local_channel = offerer.create_data_channel("foundation").await?;
                let offer = offerer.create_offer().await?;
                let answer = answerer.accept_offer(offer).await?;
                offerer.accept_answer(answer).await?;
                let remote_channel = answerer.next_data_channel().await?;

                wait_until_open(&local_channel).await?;
                wait_until_open(&remote_channel).await?;

                let forward = vec![0, 1, 127, 128, 255];
                local_channel
                    .send(BytesMut::from(forward.as_slice()))
                    .await?;
                assert_eq!(next_message(&remote_channel).await?, forward);

                let backward = vec![255, 128, 127, 1, 0];
                remote_channel
                    .send(BytesMut::from(backward.as_slice()))
                    .await?;
                assert_eq!(next_message(&local_channel).await?, backward);
                local_channel.close().await?;
                wait_until_closed(&local_channel).await?;
                Ok(())
            }
            .await;

            let offerer_close = offerer.close().await;
            let answerer_close = answerer.close().await;
            result?;
            offerer_close?;
            answerer_close
        })
        .await
        .map_err(|_| Error::Other("two-peer DataChannel test timed out".to_owned()))?
    }

    #[tokio::test]
    async fn closing_peer_ends_pending_data_channel_wait() -> Result<()> {
        let transport = PeerTransport::new_with_udp_addr("127.0.0.1:0").await?;

        timeout(Duration::from_secs(5), async {
            let (channel, close) = tokio::join!(transport.next_data_channel(), transport.close());
            assert!(close.is_ok());
            assert!(channel.is_err());
        })
        .await
        .map_err(|_| Error::Other("closing peer did not end DataChannel wait".to_owned()))?;

        let channel = timeout(Duration::from_secs(5), transport.next_data_channel())
            .await
            .map_err(|_| Error::Other("closed peer still waits for a DataChannel".to_owned()))?;
        assert!(channel.is_err());
        Ok(())
    }
}
